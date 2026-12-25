"""Разбор «мысли» (docs/architecture.md §4): ответ модели → поля нужных типов + список ошибок. Ничего не бросает.

Таблица `THOUGHT_FIELDS`: (имя, приведение, значение по умолчанию). Приведение берёт значение из JSON (нет поля = `None`)
и возвращает `(значение, класс ошибки | None)`. `None` — не ошибка; ошибка — это значение не того типа или не число.
Имена таблицы идут в том же порядке, что `THOUGHT_KEYS` в app/turn2.py (его читает tests/test_docs.py, поэтому он записан там)."""
from __future__ import annotations

import copy
import json
import logging
import math
import re

log = logging.getLogger("turn2")

FORMS = ("text", "sticker", "photo", "gif", "meme", "voice", "reaction", "silence")
LENGTHS = ("1", "1-2", "2-3", "3-5")      # перечень из THINK


def scene_value(v) -> str | None:
    """Поле scene мысли → «нет» | «флирт» | «сцена». Только точное значение (без пробелов, кавычек, точки; регистр не важен);
    любое другое непустое (отрицание, «флирт или сцена», эхо шаблона, английское) — «нет». Пусто/нет поля — None (по словам)."""
    sc = str(v if v is not None else "").strip().strip("\"'.").strip().lower()
    if not sc:
        return None
    return sc if sc in ("сцена", "флирт", "нет") else "нет"


def one_fact(ids: list[str]) -> list[str]:
    """Подсказка просит один номер: первый из F1/F2/F3 (в этом порядке), иначе F0 (у «сказать» F0 есть и так), иначе ничего."""
    pick = next((x for x in ids if x in ("F1", "F2", "F3")), None) or ("F0" if "F0" in ids else None)
    return [pick] if pick else []


def fact_ids(v) -> list[str]:
    """Поле facts мысли → ["F1", …]. Принимается "F1", "f1", 1, "1", одно значение или список, "F1, F2" и "F1 F2";
    ненужное в значении (вложенные списки, дроби, bool, слова) отбрасывается. Непустое значение, из которого не вышло ни
    одного номера, возвращается одной строкой-мусором — think() запишет её как `thought_bad_fact`, а не промолчит.
    Есть ли такой номер в этом ходе, тоже решает think()."""
    items = v if isinstance(v, list) else re.split(r"[,;\s]+", v) if isinstance(v, str) else [v]
    out = []
    for x in items:
        m = re.fullmatch(r"[Ff]?(\d+)", x.strip()) if isinstance(x, str) else None
        n = int(m.group(1)) if m else x if isinstance(x, int) and not isinstance(x, bool) and x >= 0 else None
        if n is not None and f"F{n}" not in out:
            out.append(f"F{n}")
    empty = v is None or (isinstance(v, (str, list)) and not any(str(x).strip() for x in (v if isinstance(v, list) else [v])))
    return out or ([] if empty else [str(v)[:30]])


def _bad(v) -> str:
    return "TypeError" if isinstance(v, (list, dict)) else "ValueError"


def _text(v):
    """Строка до 200 знаков; число — как строка (`use: 5` — номер мема); список и объект — ошибка."""
    if isinstance(v, (list, dict)):
        return "", "TypeError"
    return " ".join(str(v or "").split())[:200], None


def _length(v):
    ln, err = _text(v)
    if ln not in LENGTHS:                  # служебный текст из поля в чат не пускаем: первое число/диапазон из перечня, иначе пусто
        m = re.search(r"\d+(?:\s*-\s*\d+)?", ln)
        ln = re.sub(r"\s+", "", m.group(0)) if m else ""
        ln = ln if ln in LENGTHS else ""
    return ln, err


def _flag(v):
    """bool, 0/1, "0"/"1", "true"/"false" (без регистра) — по смыслу; пусто и null — False без события;
    остальное — прежнее bool(v) и ошибка."""
    if v is None or isinstance(v, bool):
        return bool(v), None
    if isinstance(v, (int, float)) and v in (0, 1):
        return bool(v), None
    if isinstance(v, str):
        w = v.strip().lower()
        if v == "":                               # пустая строка — как null; строка из пробелов — «прочее», как раньше (True) и событие
            return False, None
        if w in ("true", "1", "false", "0"):
            return w in ("true", "1"), None
    return bool(v), _bad(v)


def _answer(v):
    if v is None:
        return [], None
    if not isinstance(v, list):
        return [], "TypeError"
    out, err = [], None
    for x in v:
        s = str(x).lstrip("#")
        try:
            if isinstance(x, (str, int)) and not isinstance(x, bool) and s.isdigit():
                out.append(int(s))
                continue
        except ValueError:                 # «²» — цифра для isdigit, но не для int; очень длинное число
            pass
        err = "ValueError"
    return out, err


def _reply_to(v):
    if not v:
        return None, None
    s = str(v).lstrip("#")
    try:
        if s.isdigit():
            return int(s), None
    except ValueError:
        pass
    return None, "ValueError"


def _worth(v):
    if v is None:
        return None, None
    if isinstance(v, (bool, list, dict)):
        return None, "TypeError"
    w = str(v).strip()
    if not w:
        return None, None
    if not re.fullmatch(r"\d+(\.\d+)?", w) or not math.isfinite(float(w)):   # 400 цифр → inf: раньше падало
        return None, "ValueError"
    return max(0, min(10, int(float(w)))), None


def _form(v):
    return (v if isinstance(v, str) and v in FORMS else "text"), None


def _need(v):
    nd = re.split(r"[,;\s]+", v) if isinstance(v, str) else v if isinstance(v, list) else []
    return list(dict.fromkeys(g for x in nd if isinstance(x, str) and (g := x.strip().lower()))), None


THOUGHT_FIELDS = (
    ("other", _text, ""), ("answer", _answer, []), ("reply_to", _reply_to, None), ("feel", _text, ""), ("want", _text, ""),
    ("form", _form, "text"), ("length", _length, ""), ("use", _text, ""), ("serious", _flag, False), ("task", _flag, False),
    ("need", _need, []), ("worth", _worth, None), ("scene", lambda v: (scene_value(v), None), None),
    ("facts", lambda v: (fact_ids(v), None), []), ("about_owner", _flag, False),
)


def parse_thought_full(text: str) -> tuple[dict, list[tuple[str, str]]]:
    """JSON мысли → (мысль, ошибки). Ошибка — пара (поле, класс); не разобрался весь JSON — поле «json».
    Не бросает ни на каком вводе: плохое поле берёт значение по умолчанию, плохой JSON — пустая мысль (ответит просто текстом)."""
    errors: list[tuple[str, str]] = []
    raw: dict = {}
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        errors.append(("json", "ValueError"))
    else:
        try:
            raw = json.loads(m.group(0))
        except Exception as e:             # ValueError, RecursionError на глубокой вложенности
            errors.append(("json", type(e).__name__))
    t = {}
    for name, fn, default in THOUGHT_FIELDS:
        try:
            t[name], err = fn(raw.get(name))
        except Exception as e:             # поле второстепенное: сбой в нём не роняет ход
            log.warning("мысль: поле %s не разобралось: %r", name, raw.get(name))
            t[name], err = copy.copy(default), type(e).__name__
        if err:
            errors.append((name, err))
    return t, errors


def parse_thought(text: str) -> dict:
    """То же без списка ошибок."""
    return parse_thought_full(text)[0]
