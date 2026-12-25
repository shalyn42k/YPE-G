"""Язык ответа: русский или английский — по тому, на каком пишет собеседник.

- `persona.language` (persona.json → "language": "ru" | "en") — язык персоны по умолчанию: на нём она начинает новый чат.
- `chat.langAuto` (по умолчанию true) — переходить на язык собеседника. Решает его последнее сообщение, где ≥12 букв
  и ≥80% из них одного алфавита (или вся его пачка вместе): короткие «ok», «lol», «ага» язык не переключают — но в новом
  чате, где языка ещё нет, задают его (≥3 буквы), иначе первый ответ ушёл бы на языке персоны. Язык запоминается на чат
  (db `lang:<chat>`) — когда персона пишет первой, берётся он.
- Пометка хода — каждый ход: тексты движка на английском, модель должна знать язык чата.
- `owner.langLevel` ({"en": "B2"}) — уровень владельца в языке чата: пометка «пиши понятно, объясняй просто, когда
  спрашивает».
- `STYLE.<язык>.md` в папке персоны — её манера на этом языке; в ход идёт только файл языка чата (`style_for_lang`).
Тексты движка для модели — на английском; пометка велит отвечать на языке чата.
"""
from __future__ import annotations

import re

from app.skills import hook

LANGS = ("ru", "en")
MIN_LETTERS = 12
FIRST_LETTERS = 3      # первое сообщение нового чата: язык задаёт и короткое «ага» / «hey» (переключает — только длинное)
SHARE = 0.8
_CYR = re.compile(r"[а-яё]", re.I)
_LAT = re.compile(r"[a-z]", re.I)
_NOISE = re.compile(r"https?://\S+|@\w+|\[\[[^\]]*\]\]|#\w+")

NOTE = {
    "en": ("[Language: this chat is in English. Reply ONLY in English, the way a native speaker your age texts: casual "
           "spoken English with slang and abbreviations — not a textbook and not a translation. Think in English too. "
           "Queries to your own catalogs (sticker_send, media_send, memory_search) — in the language your own files are "
           "written in; gif_send and sticker_find search all of Telegram — English works best there.]"),
    "ru": ("[Language: this chat is in Russian. Reply ONLY in Russian, the way a native speaker your age texts: lively "
           "colloquial Russian with slang — not a translation from English. These notes are in English; that is not "
           "the chat language. Think in Russian too.]"),
}


def detect(text: str, min_letters: int = MIN_LETTERS) -> str | None:
    """'ru' / 'en' — если в тексте хватает букв и почти все из одного алфавита; иначе None (не понять)."""
    t = _NOISE.sub(" ", text or "")
    c, l = len(_CYR.findall(t)), len(_LAT.findall(t))
    total = c + l
    if total < min_letters:
        return None
    if c >= SHARE * total:
        return "ru"
    if l >= SHARE * total:
        return "en"
    return None


def default(cfg) -> str:
    v = str(cfg.get("persona.language") or "ru").lower()
    return v if v in LANGS else "ru"


def chat_lang(ctx, chat_id: int | None = None) -> str:
    """Язык этого чата: запомненный по сообщениям собеседника или язык персоны по умолчанию."""
    if not ctx.cfg.get("chat.langAuto", True):
        return default(ctx.cfg)
    return ctx.db.get(f"lang:{chat_id or ctx.chat_id}") or default(ctx.cfg)


def observe(ctx) -> str | None:
    """Посмотреть новые сообщения собеседника (с конца) и запомнить язык чата. Вернуть найденный или None."""
    if not ctx.cfg.get("chat.langAuto", True):
        return None
    batch = ctx.batch or []
    name = str(ctx.cfg.get("persona.name") or "").strip()
    # имя персоны — не язык: «Alex, рассуди нас» по-русски, хоть имя и латиницей
    own = (lambda t: re.sub(re.escape(name), " ", t or "", flags=re.I)) if len(name) >= 2 else (lambda t: t or "")
    first = not ctx.db.get(f"lang:{ctx.chat_id}")     # язык чата ещё не знаем: и «ага» лучше, чем умолчание персоны
    for m in reversed(batch):
        lang = detect(own(m.text), FIRST_LETTERS if first else MIN_LETTERS)
        if lang:
            ctx.db.set(f"lang:{ctx.chat_id}", lang)
            return lang
    lang = detect(own(" ".join(m.text or "" for m in batch)), 8) if len(batch) > 1 else None   # «привет» + «как ты» — по отдельности коротко, вместе ясно
    if not lang and first:      # группа: до этого персона молчала и язык не смотрели — по тому, что писали в чате
        rows = ctx.db.recent_messages(ctx.chat_id, 12)
        lang = detect(own(" ".join(r["text"] or "" for r in rows if r["direction"] == "in")), MIN_LETTERS)
    if lang:
        ctx.db.set(f"lang:{ctx.chat_id}", lang)
    return lang


LEVEL = ("[The owner is not a native speaker of this language (level {lvl}). Write so they can follow: slang is fine, "
         "but not in every other word. If they ask what a word or phrase means or ask you to explain — first explain "
         "simply, in one sentence. Comment on their mistakes kindly and rarely, not on every one.]")


def his_level(ctx, lang: str) -> str | None:
    """owner.langLevel: {"en": "B2"} — уровень владельца в языке чата (не задан или «native» — носитель)."""
    lvl = (ctx.cfg.get("owner.langLevel") or {}).get(lang)
    return None if not lvl or str(lvl).lower() in ("native", "c2") else str(lvl)


@hook("notes", order=90, guest=True)
def lang_note(ctx, topic):
    observe(ctx)
    lang = chat_lang(ctx)
    ctx.report["lang"] = lang
    lvl = his_level(ctx, lang) if not ctx.is_foreign_chat else None
    note = NOTE[lang]                     # тексты движка на английском — язык чата называем всегда
    if lvl:
        note = ((note + "\n") if note else "") + LEVEL.format(lvl=lvl)
    return note


@hook("outgoing", order=12)
def wrong_lang(ctx, text: str) -> str:
    """В английском чате вырезать абзацы по-русски: модель срывается на язык подсказок и описаний стикеров/фото
    (они на русском). Русские вставки внутри английской фразы не трогаем — режется только абзац почти целиком
    кириллицей. Остался пустой ответ — лучше промолчать, чем ответить не на том языке."""
    if chat_lang(ctx) != "en":
        return text
    row = ctx.db.conn.execute("SELECT text FROM messages WHERE chat_id=? AND direction='in' ORDER BY ts DESC, id DESC "
                              "LIMIT 1", (ctx.chat_id,)).fetchone()
    his = _NOISE.sub(" ", (row[0] or "") if row else "")
    if len(_CYR.findall(his)) > len(_LAT.findall(his)):   # собеседник сам пишет по-русски — русский ответ не «не тот язык»
        return text
    paras = re.split(r"\n\s*\n", text)
    def ru(p):
        t = _NOISE.sub(" ", p)
        c, l = len(_CYR.findall(t)), len(_LAT.findall(t))
        return c >= 3 and c >= SHARE * (c + l)
    keep = [p for p in paras if not ru(p)]
    if len(keep) != len(paras):
        ctx.db.event("suppressed", what="lang", text=text[:160])
        if not keep:
            ctx.report["redo"] = "written not in the other person's language — answer in their language"   # весь ответ не на языке чата — движок переспросит раз
    return "\n\n".join(keep).strip()


@hook("system", order=5, guest=True)
def style_for_lang(ctx):
    """STYLE.<язык>.md — манера персоны на языке этого чата. Подмешивается только нужный язык: в русском чате модель
    не видит английских заготовок (и наоборот) и не переводит их. Нет файла — ничего (весь стиль в STYLE.md, как
    раньше)."""
    lang = chat_lang(ctx)
    doc = ctx.persona.doc(f"STYLE.{lang}.md") if getattr(ctx, "persona", None) else None
    return doc.body.strip() if doc and doc.body.strip() else None
