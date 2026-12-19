"""Манера из цифр → в md: числа style.chat (из экспорта или тюнинга) превращаются в раздел
«## Как выглядят мои сообщения» STYLE.<язык>.md персоны. Дальше это правится в md, а ход v2 текст кодом не переписывает.

  python -m tools.builder manner <папка персоны> [--persona <id>]   — дописать/обновить раздел в STYLE.ru.md / STYLE.en.md / STYLE.md
"""
from __future__ import annotations

import json
import re
from pathlib import Path

HEAD = {"ru": "## Как выглядят мои сообщения", "en": "## How my messages look"}


def _pct(x) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return 0.0


def section(chat: dict, lang: str = "ru") -> str:
    """Числа → короткие правила формы. Только форма (запятые, точки, регистр, длина), не слова и не характер."""
    c, ru = chat or {}, lang == "ru"
    out = []
    dc = _pct(c.get("dropCommas"))
    if dc >= 0.8:
        out.append("запятых почти нет" if ru else "almost no commas")
    elif dc >= 0.4:
        out.append("запятые через раз" if ru else "commas only sometimes")
    if c.get("dropEndDot"):
        out.append("точку в конце не ставлю (точка — когда холодно или злюсь)" if ru
                   else "no full stop at the end (a dot means I'm cold or annoyed)")
    lo = _pct(c.get("lowerStart"))
    if lo >= 0.8:
        out.append("пишу с маленькой буквы, почти всегда" if ru else "lowercase start, almost always")
    elif lo >= 0.4:
        out.append("с маленькой буквы чаще, чем с большой" if ru else "lowercase more often than not")
    cc = _pct(c.get("capsChance"))
    if cc >= 0.1:
        k = max(2, round(1 / cc))
        out.append(f"на эмоциях бывает капс (ахахах → АХАХАХ) — примерно раз из {k}" if ru
                   else f"caps on strong emotion (lol → LMAO) — about one time in {k}")
    sw = int(_pct(c.get("splitWords")))
    if sw:
        out.append(f"длинную мысль режу на короткие сообщения, по {sw} слов и меньше — каждое с новой строки" if ru
                   else f"a long thought becomes several short messages, {sw} words or fewer — each on its own line")
    if not out:
        return ""
    return HEAD["ru" if ru else "en"] + "\n" + "\n".join(f"- {x}" for x in out) + "\n"


def upsert(path: Path, sec: str, lang: str) -> bool:
    """Вставить/заменить раздел в файле. True — файл изменён."""
    if not sec:
        return False
    body = path.read_text(encoding="utf-8") if path.exists() else ""
    head = HEAD["ru" if lang == "ru" else "en"]
    if head in body:
        i = body.index(head)
        m = re.compile(r"^## ", re.M).search(body, i + len(head))
        rest = body[m.start():] if m else ""
        new = body[:i] + sec + ("\n" + rest if rest else "")
    else:
        new = body.rstrip("\n") + ("\n\n" if body.strip() else "") + sec
    if new == body:
        return False
    path.write_text(new, encoding="utf-8")
    return True


def apply(persona_dir: Path, chat: dict | None = None) -> list[str]:
    """Для каждого STYLE.<язык>.md (или STYLE.md, если языковых нет) — раздел формы. Вернёт изменённые файлы."""
    d = Path(persona_dir)
    if chat is None:
        pj = d / "persona.json"
        chat = ((json.loads(pj.read_text(encoding="utf-8")) if pj.exists() else {}).get("style") or {}).get("chat") or {}
    files = [(d / f"STYLE.{lang}.md", lang) for lang in ("ru", "en") if (d / f"STYLE.{lang}.md").exists()] \
        or [(d / "STYLE.md", "ru")]
    return [str(p) for p, lang in files if upsert(p, section(chat, lang), lang)]
