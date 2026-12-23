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


# --- срез длины по пузырям (хук core/chat/length.py): единица счёта — непустая строка пузыря после деления ------------
ACTION_LINE = re.compile(r"^\s*\*[^*\n]+\*\s*$")     # ремарка целой строкой; «*действие* слова» — реплика
UNLIMITED = 10 ** 6


def _units(b: Bubble) -> list[str]:
    """Строки пузыря, из которых он весит; код (```) — одна единица, не режется."""
    return [b.text] if "```" in b.text else [ln for ln in b.text.split("\n") if ln.strip()]


def _is_action(u: str) -> bool:
    return "```" not in u and bool(ACTION_LINE.match(u))


def count_lines(text: str) -> tuple[int, int]:
    """(строк, из них ремарок) в тексте после деления на пузыри, без склейки хвоста по maxBubbles."""
    units = [u for b in split_bubbles(text, UNLIMITED) for u in _units(b)]
    return len(units), sum(_is_action(u) for u in units)


def voice_mode(get) -> tuple[bool, int | None, str]:
    """Режим счёта ремарок из behavior.voice (get — cfg.get): (actionsInLength, actionsMax, имя). Неверный тип — как без ключа."""
    in_length = get("behavior.voice.actionsInLength", False) is True
    mx = get("behavior.voice.actionsMax", None)
    mx = mx if type(mx) is int and 0 <= mx <= 3 else None
    return in_length, mx, "in_length" if in_length else f"max:{mx}" if mx is not None else "free"


def cap_bubbles(text: str, allow: int, in_length: bool = False, actions_max: int | None = None) -> tuple[str, dict]:
    """Не больше `allow` реплик (строк пузырей). Ремарка — строка `*…*` целиком.
    - ни одного режима: ремарки не считаются, всего строк не больше 2 × allow;
    - in_length: ремарка считается строкой наравне с репликой;
    - actions_max: оставляются первые N ремарок, лишние убираются (реплики не трогаются, счёт реплик как в свободном режиме).
    Режется хвост по пузырям; не влезший пузырь оставляет первые влезающие строки. Нет среза — тот же текст. Срез —
    пузыри через пустую строку, цитата возвращается меткой. Режимы in_length / actions_max: если реплика была, а после
    среза не осталась, последняя оставленная ремарка заменяется первой репликой. → (текст, {"cut": сколько строк})."""
    bubbles = split_bubbles(text, UNLIMITED)
    spoken = acts = total = cut = 0
    kept: list[tuple[list[str], int | None]] = []
    stop = False
    for b in bubbles:
        keep: list[str] = []
        for u in _units(b):
            if stop:
                cut += 1
                continue
            act = _is_action(u)
            if in_length:
                over = spoken + acts >= allow
            elif actions_max is not None:
                if act and acts >= actions_max:      # лишняя ремарка уходит одна, реплики вокруг остаются
                    cut += 1
                    continue
                over = not act and spoken >= allow
            else:
                over = (not act and spoken >= allow) or total >= 2 * allow
            if over:
                stop, cut = True, cut + 1
                continue
            spoken, acts, total = spoken + (not act), acts + act, total + 1
            keep.append(u)
        if keep:
            kept.append((keep, b.reply_to))
    if not cut:
        return text, {"cut": 0}
    info = {"cut": cut}
    if (in_length or actions_max is not None) and not any(not _is_action(u) for k, _ in kept for u in k):
        first = next(((u, b.reply_to) for b in bubbles for u in _units(b) if not _is_action(u)), None)
        if first:
            for i in range(len(kept) - 1, -1, -1):
                acts_at = [j for j, u in enumerate(kept[i][0]) if _is_action(u)]
                if acts_at:
                    kept[i][0].pop(acts_at[-1])
                    if not kept[i][0]:
                        kept.pop(i)
                    break
            kept.append(([first[0]], first[1]))
    if not kept:                                  # текст не должен стать пустым: остаётся первая строка
        first = next(((u, b.reply_to) for b in bubbles for u in _units(b)), None)
        if first:
            kept.append(([first[0]], first[1]))
            info["kept_first"] = True
    out = []
    for units, reply in kept:
        body = "\n".join(units)
        if reply is not None:
            body = ("[[reply_to_current]] " if reply == -1 else f"[[reply_to:{reply}]] ") + body
        out.append(body)
    return "\n\n".join(out), info


def place_cap(report: dict, text: str | None, length: str, extra) -> None:
    """Ход v2 при lengthAfterHooks: предел для хука и сырой счёт для мерки (нет цифр в length — предела нет)."""
    for k in ("length_cap", "length_raw", "length_cut"):
        report.pop(k, None)                        # повтор после фильтра — предел и мерка заново
    nums = [int(x) for x in re.findall(r"\d+", length or "")]
    if nums:
        allow = max(nums) + (extra if type(extra) is int and 0 <= extra <= 3 else 1)
        report["length_cap"] = {"length": length, "allow": allow, "extra": extra}
        report["length_raw"] = count_lines(text or "")


def length_event(report: dict, get, sent: list) -> dict | None:
    """Поля события length_cut для хода, где был предел (иначе None); хук мог не отработать (hook: false)."""
    cap = report.get("length_cap")
    if not cap:
        return None
    raw, hook = report.get("length_raw") or (0, 0), report.get("length_cut")
    return {"length": cap["length"], "allow": cap["allow"], "mode": voice_mode(get)[2], "hook": hook is not None,
            "lines_raw": raw[0], "actions_raw": raw[1], **(hook or {}), "sent": len(sent)}
