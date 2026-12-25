"""Затёртые «наши шутки». Модель хватается за одну и ту же отсылку («покойник») в каждом втором разговоре —
у живого человека шутка живёт, пока её говорят редко.

- `style.catchphrases` — коронные фразы/отсылки персоны (список). `style.catchphraseDaily` — сколько раз за сутки можно (1).
- Уже было за сутки — в пометки хода: «сегодня уже говорила — не повторяй».
- Всё равно сказала — пузырь с этой фразой выкидывается (если в ответе есть другие пузыри; единственный — оставляем).
- Постоянные формы персоны из `style.replace` (например «покойной ночи» вместо «спокойной ночи») — не шутка и не считаются.
"""
from __future__ import annotations

import time

from app.skills import hook

DAY = 24 * 3600


def phrases(ctx) -> list[str]:
    return [p.strip().lower() for p in (ctx.cfg.get("style.catchphrases") or []) if isinstance(p, str) and p.strip()]


def _key(p: str) -> str:
    """Чем искать фразу в тексте: одно слово — без окончания («покойник» → «покойн», найдёт «покойной»)."""
    return p[:max(4, len(p) - 2)] if " " not in p else p


def _plain(ctx, text: str) -> str:
    """Текст без постоянных форм персоны (правые части style.replace) — их ищем не как шутку."""
    from core.core.filters import _replace_pairs
    t = (text or "").lower()
    for _, to in _replace_pairs(ctx.cfg.get("style", {}) or {}):
        if to:
            t = t.replace(str(to).lower(), " ")
    return t


def used_today(ctx) -> dict[str, int]:
    ps = phrases(ctx)
    if not ps:
        return {}
    here = (" AND chat_id=?", (ctx.chat_id,)) if ctx.is_foreign_chat else ("", ())   # other chats' words stay there
    rows = ctx.db.conn.execute("SELECT text FROM messages WHERE direction='out' AND ts>?" + here[0],
                               (time.time() - DAY, *here[1])).fetchall()
    texts = [_plain(ctx, r["text"]) for r in rows]
    return {p: n for p in ps if (n := sum(_key(p) in t for t in texts))}


def _limit(ctx) -> int:
    return int(ctx.cfg.get("style.catchphraseDaily") or 1)


@hook("notes", order=14, guest=True)
def catchphrases_note(ctx, topic):
    worn = [p for p, n in used_today(ctx).items() if n >= _limit(ctx)]
    ctx.report["worn"] = worn
    if not worn:
        return None
    return ("[Today you have already said: " + ", ".join(f"«{p}»" for p in worn) +
            ". Do not repeat these jokes and references — they wear out; say it differently or just answer to the point.]")


@hook("outgoing", order=56)
def catchphrases_outgoing(ctx, text: str) -> str:
    worn = ctx.report.get("worn")
    if worn is None:
        worn = [p for p, n in used_today(ctx).items() if n >= _limit(ctx)]
    if not worn:
        return text
    parts = text.split("\n\n")
    keep = [x for x in parts if not any(_key(p) in _plain(ctx, x) for p in worn)]
    if len(keep) == len(parts) or not any(x.strip() for x in keep):
        return text
    ctx.db.event("suppressed", what="catchphrase", phrases=worn)
    return "\n\n".join(keep)
