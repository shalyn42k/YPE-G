"""Примеры реплик персоны по ситуациям — из файла персоны «примеры.md», а не из кода.

Формат: разделы «## <ключ>» и пункты «- …». Ключи, которые читает движок:
  подкол    — ответки на шутку/подкол (редактор, укорачивание на рофл)
  мем       — реакции на присланный мем/картинку/видео
  образы    — пары «как НЕ надо → как персона»: выдуманные сравнения и как сказать проще
  прощание  — как персона прощается на ночь (ещё и признак «легла спать»)
  мат       — какие крепкие словечки у персоны бывают
  сонная    — что буркнуть сквозь сон на болтовню (раньше behavior.sleep.groggy)
  поторопить — подкол, когда собеседник долго печатает (раньше behavior.tease)
  коротко   — ответы в 1–3 слова (кубик «совсем коротко»)
  реакции   — какими эмодзи персона ставит реакцию вместо ответа
Нет файла или раздела — движок берёт нейтральные примеры (DEFAULTS), без чужого характера.
"""
from __future__ import annotations

import re

from app.persona import GuestPersona

DEFAULTS = {                    # только общие слова языка; манера персоны (подколы, мемы, образы) — в её примеры.md
    "коротко": ["да", "ага", "щас"],
    "прощание": ["спокойной ночи", "я спать", "до завтра"],
}


def examples(ctx, key: str, n: int = 8, persona=None) -> list[str]:
    """persona — whose files to read, when the line goes to another chat than ctx's."""
    persona = persona or getattr(ctx, "persona", None)
    doc = persona.doc("примеры.md") if persona else None
    if doc:
        m = re.search(rf"^##\s*{re.escape(key)}\b[^\n]*\n(.*?)(?=^##\s|\Z)", doc.body, re.M | re.S | re.I)
        if m:
            items = [l.strip()[1:].strip() for l in m.group(1).splitlines() if l.strip().startswith(("-", "•", "*"))]
            if items:
                return items[:n]
    return DEFAULTS.get(key, [])[:n]


def quoted(ctx, key: str, n: int = 8) -> str:
    return ", ".join(f"«{x}»" if not x.startswith("«") else x for x in examples(ctx, key, n))


def canned(ctx, key: str, cfg_key: str, default: list[str], persona=None) -> list[str]:
    """Готовые фразы: раздел «## <key>» в примеры.md → список из конфига (cfg_key) → нейтральные default."""
    who = persona or getattr(ctx, "persona", None)
    if isinstance(who, GuestPersona):                # persona.json phrases are for the owner: guest/примеры.md or the neutral ones
        return examples(ctx, key, 20, persona) or list(default)
    return examples(ctx, key, 20, persona) or list((getattr(ctx, "cfg", None) and ctx.cfg.get(cfg_key)) or []) or list(default)
