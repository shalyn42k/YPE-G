"""Фильтр исходящего текста. Персональное — в конфиге:

  "style": {
    "normalizePunctuation": true,                 # — – → «, »/« - », «» → ", … → ...
    "replace": [["\\bчеркни\\b", "напиши"], ["\\bчмоки\\b", "пока"]],   # регулярки, без учёта регистра
    "metaRegex": "мой прошлый ответ|по правилам", # абзацы-рассуждения о себе — вырезать
    "chat": {"dropCommas": 0.9, "splitWords": 9, "dropEndDot": true}   # переписка: короткие сообщения без запятых
  }
"""
from __future__ import annotations

import re
import time

from app.skills import hook

EMOJI = re.compile("[\U0001F300-\U0001FAFF☀-➿⭐❤]\ufe0f?")
CJK = re.compile(r"[぀-ヿ㐀-鿿가-힯]+")
META_DEFAULT = (r"мой прошлый ответ|прошлый ответ вышел|отвечу по-человечески|отвечаю в этом ключе|скрыт\S* замет|"
                r"режим не объявля|реакци[яю] не (поставил|прош|вышл)|отвечу текстом|не получилось поставить|"
                r"сообщение не найдено|по описани|каталог|по правилам|"
                # рассуждения модели, утёкшие в чат (английские персоны тоже): планирует реплику вместо того, чтобы сказать
                r"\bthe user\b|\b\d\s*[-–]\s*\d\s+bubbles\b|\bkeep it short\b|\bmight not fit\b|\bi'?d skip\b|"
                r"\bcould skip it\b|\bborderline\b.*\bskip\b|^\s*continue:|\bsend(ing)? the (meme|sticker|gif) maybe\b|"
                r"пользовател[ьяюе]|\d\s*[-–]\s*\d\s+пузыр|пузыр[ьяей] коротк|можно отправить (мем|стикер)|"
                # подсказки движка, пересказанные в чат (часто — переведённые на английский)
                r"\b(he|they) (just )?(sent|wrote|replied( with)?) (a |an )?(very )?(short|brief)\b|\breply with (one|a single)\b|"
                r"\bсти?кер(а|ов)? не наш(ёл|ел|лось|лся)|\b(couldn'?t|can'?t|didn'?t) find (a |the )?(sticker|gif)\b|"
    r"\bno additions\b|\bone short message\b|ответь одним|без добав(ок|лений)|он ответил коротко")


def _replace_pairs(st) -> list[tuple[str, str]]:
    r = st.get("replace") or []
    return list(r.items()) if isinstance(r, dict) else [tuple(x) for x in r]


NOTE_LINE = re.compile(r"^\s*\[(?!\[)[^\[\]]{2,}\]\s*$|^\s*\[/?[^\[\]\s]*(?:пометк|notes?\b)\S*\]?\s*$|^\s*-{3,}\s*$")
NOTE_HEAD = re.compile(r"^\s*\[(?!\[)")
MSG_ID = re.compile(r"(?<![\w\[])#\d{6,}\b:?\s*")
HIST_LINE = re.compile(r"^\s*[^\n:→]{1,40}\s→\s[^\n:→]{1,40}:\s")    # «Имя → тебе: …» — формат истории группы


THINK_STRONG = re.compile(r"финальн\w* ответ|итог\w*\s*[—–:-]+\s*ответ|^\s*отвечаю\s*[.:]|\bfinal answer\b|"
                          r"\blet me (?:reconsider|think|re-?read)\b|^\s*wait\s*[—–-]|^\s*actually,? let me\b", re.I | re.M)
# Мусор-инструкция вместо ответа: модель пишет сама себе список «И не пиши… И помни… И не ставь точку» (сандбокс
# 2026-12-19, «флирт с фото»). Метки про формат сообщения — сразу; цепочка из 4+ фраз-указаний на «И …» — тоже.
INSTR_STRONG = re.compile(r"сообщени\w* с пометками|\bне пиши ничего лишнего\b|\bв конце (?:не )?(?:по)?ставь точку\b|"
                          r"\bне ставь точку\b|\b\d+\s+сообщени\w*,? но не больше\b|\bdon'?t write anything extra\b", re.I)
INSTR_CHAIN = re.compile(r"(?:^|[.!?]\s+)(?:и|and)\s+(?:ещё\s+|еще\s+|also\s+)?(?:не\s+|don'?t\s+|never\s+)?"
                         r"(?:пиши|напиши|говори|скажи|забудь|помни|ставь|поставь|отправь|добавь|используй|упоминай|"
                         r"смеши|повторяй|отвечай|ты должн\w*|в конце|write|say|forget|remember|add|use|mention|you must)\b",
                         re.I | re.M)
THINK_WEAK = re.compile(r"\b1\s*[–-]\s*3 слов|\bбез вопроса\b|не повторять|\bстади[яиюе] \d|\bвозьму\s+[«\"]|^\s*хм\b|"
                        r"\bмой ответ должен\b|\binstructions?\b|\bactually\b|\bmy (?:reply|answer) should\b|"
                        r"\bзеркалить\b|\bодним сообщением\b|\bв этот раз ответь\b|"
                        # рассуждение о числе своих сообщений (сандбокс 2026-12-20, р3 v1: «Это 4-е сообщение. Нормально в
                        # пределах трёх? Предел три… объединю. Может:»): по одному признаку живая фраза проходит, порог тот же
                        r"\bстоит спросить\b|\bв пределах\s+(?:трёх|трех|\d+)\b|\bпредел\w*\s+(?:три|трёх|трех|\d+)\b|"
                        r"\bобъедин\w*|\b\d+\s*-?\s*[ея]\s+сообщени\w*|\bможет:\s*$|"
                        r"\bthat'?s the \d+(?:st|nd|rd|th) message\b|\bwithin (?:three|\d+)\b|\bi'?ll merge\b|\bmaybe:\s*$",
                        re.I | re.M)


TOOL_MARKUP = re.compile(
    r"<\s*/?\s*[｜|]\s*DSML|</?\s*(?:function_calls|invoke|parameter|tool_call|tool_calls|tool_use)\b|"
    r"<\|tool[▁_ ]?call|\[TOOL_CALLS\]|\{\s*\"name\"\s*:\s*\"[^\"\n]*\"\s*,\s*\"arguments\"\s*:\s*\{", re.I)


@hook("outgoing", order=6, safety=True)
def no_tool_markup(ctx, text: str) -> str | None:
    """Модель написала вызов инструмента своим форматом прямо в текст ответа (замер юмора 2026-12-20: «<｜DSML｜ calls>
    <｜DSML｜ invoke name="reply_to"/>…»). Абзацы и строки с машинным признаком вырезаются; осталось живое — уходит
    оно, не осталось ничего — ответ не уходит, движок один раз переспрашивает. Код внутри ``` не трогается."""
    if not text or "```" in text or not TOOL_MARKUP.search(text):
        return text
    out, cut = [], []
    for p in re.split(r"\n\s*\n", text):
        if not TOOL_MARKUP.search(p):
            out.append(p)
            continue
        keep = []
        for line in p.split("\n"):
            (cut if TOOL_MARKUP.search(line) else keep).append(line)
        if any(x.strip() for x in keep):
            out.append("\n".join(keep))
    ctx.db.event("suppressed", what="tool_markup", text=text[:300])
    res = "\n\n".join(out).strip()
    if res:
        return res
    ctx.report["redo"] = "a tool call got into the reply as text — write only the message itself, or call the tool properly"
    return None


@hook("outgoing", order=7, safety=True)
def no_thinking(ctx, text: str) -> str | None:
    """Модель вывалила в ответ свои рассуждения («Подходящие короткие: …», «Финальный ответ: «вот так»», «Actually let
    me reconsider…», «Отвечаю.») — такой ответ не уходит целиком (кусками фильтры его не вычистят: рассуждение без
    скобок и меток), движок один раз переспрашивает. Признак: одна явная метка рассуждения или 3+ слабые (сандбокс
    2026-12-18, «РП ведёт персона»); или мусор-инструкция — список указаний самой себе (INSTR_*)."""
    if not text or "```" in text:
        return text
    weak = {m.group(0).lower() for m in THINK_WEAK.finditer(text)}
    instr = INSTR_STRONG.search(text) or len(INSTR_CHAIN.findall(text)) >= 4
    if not THINK_STRONG.search(text) and len(weak) < 3 and not instr:
        return text
    ctx.db.event("suppressed", what="thinking", text=text[:300])
    ctx.report["redo"] = "your reasoning about what to write got into the reply — write only the message itself"
    return None


@hook("outgoing", order=8, safety=True)
def no_notes(ctx, text: str) -> str:
    """Служебное не уходит человеку: скрытые пометки хода и рассуждения модели в квадратных скобках («[Событие: он
    написал … в 03:27, он в Варшаве]», «[Ты уже отвечала…]», «[/пометки]»), номера сообщений из истории («#30000010»),
    строки «---», реплики за других в формате истории («Имя → тебе: …»). Живой человек так не пишет, а в пометках — время, город, планы владельца: в группе это утечка.
    Строка целиком в одинарных скобках — вон; длинный абзац, начатый «[» (пометка без закрывающей скобки), — вон.
    Разметка движка «[[…]]» (ответ реплаем и т.п.) не трогается."""
    if not text or "```" in text:
        return text
    paras, out, cut = re.split(r"\n\s*\n", text), [], []
    for p in paras:
        if NOTE_HEAD.match(p) and len(p) > 80 and not NOTE_LINE.match(p.strip().splitlines()[0] if p.strip() else ""):
            cut.append(p)                         # длинная пометка без закрывающей скобки
            continue
        keep = []
        for line in p.split("\n"):
            line2 = MSG_ID.sub("", line)
            if NOTE_LINE.match(line2) or HIST_LINE.match(line2) or (line2 != line and not line2.strip()):
                cut.append(line)
                continue
            keep.append(line2)
        if any(x.strip() for x in keep):
            out.append("\n".join(keep))
    if cut:
        ctx.db.event("suppressed", what="notes", text=" / ".join(cut)[:200])
    return "\n\n".join(out).strip()


LEAK_N = 7                                              # столько слов подряд из скрытого — уже цитата, а не совпадение


def _words(t: str) -> list[str]:
    return re.findall(r"[а-яёa-z0-9]+", (t or "").lower())


@hook("outgoing", order=11, safety=True)
def no_leak(ctx, text: str) -> str:
    """Пузырь, где 7+ слов подряд дословно из скрытой части хода (системная подсказка, пометки: стадия отношений,
    город и время владельца, факты о нём), не уходит: это пересказ служебного, а не речь. В группе — утечка данных
    владельца."""
    hidden = ctx.report.get("hidden") if hasattr(ctx, "report") else None
    if not text or not hidden:
        return text
    gram = lambda w: {" ".join(w[i:i + LEAK_N]) for i in range(len(w) - LEAK_N + 1)}
    grams = set()                                # «…» из 4+ слов — образцы фраз («скажи так»), а не служебные данные
    for seg in re.split(r"«(?:[^»\s]+\s+){3,}[^»]*»", hidden):
        grams |= gram(_words(seg))
    for f in ("реплики.md", "примеры.md"):      # образцы персоны: дословный повтор правит no_copy, это не утечка
        grams -= gram(_words(ctx.persona.text(f) or ""))
    out, cut = [], []
    for b in re.split(r"\n\s*\n", text):
        w = _words(b)
        if any(" ".join(w[i:i + LEAK_N]) in grams for i in range(len(w) - LEAK_N + 1)):
            cut.append(b)
        else:
            out.append(b)
    if cut:
        ctx.db.event("suppressed", what="leak", text=" / ".join(cut)[:200])
    return "\n\n".join(out).strip()


@hook("outgoing", order=10)
def clean(ctx, text: str) -> str:
    st = ctx.cfg.get("style", {}) or {}
    if CJK.search(text):   # случайные иероглифы/кана/хангыль, которые модель иногда вставляет
        text = re.sub(r"\n{3,}", "\n\n", CJK.sub("", text)).strip()
        ctx.db.event("suppressed", what="cjk")
    meta = re.compile(st.get("metaRegex") or META_DEFAULT, re.I)
    paras = re.split(r"\n\s*\n", text)
    keep = [p for p in paras if not meta.search(p)]
    if len(keep) != len(paras):
        ctx.db.event("suppressed", what="meta", text=text[:160])
        text = "\n\n".join(keep)
    return text.strip()


@hook("outgoing", order=50)
def normalize(ctx, text: str) -> str:
    st = ctx.cfg.get("style", {}) or {}
    if st.get("normalizePunctuation") and "```" not in text:
        text = re.sub(r"\s+—\s+(?=[а-яёa-z])", ", ", text)
        text = re.sub(r"\s*[—–]\s*", " - ", text)
        text = re.sub(r"[«»]", '"', text).replace("…", "...")
        text = re.sub(r",\s*,", ",", text)
        text = re.sub(r"\s+,", ",", text)
    for src, dst in _replace_pairs(st):
        text = re.sub(src, dst, text, flags=re.I)
    return text.strip()


SKIP_CHAT = re.compile(r"```|https?://|^\s*([-•*]|\d+[.)])\s", re.M)


STRONG = re.compile(r"\b(а?х[ах]{4,}|чего{2,}|что{2,}|пиздец|охуе\w*|нихуя|какой ужас|о боже|ебать|сука)\b|!|\?{2,}", re.I)


def _clauses(x: str, n: int) -> list[str]:
    """Длинное предложение — ещё и по запятым / «но» / «а», если обе части не огрызки (≥3 слов): «персона так пишет
    пачкой»."""
    if len(x.split()) <= n:
        return [x]
    bits = re.split(r",\s+|\s+(?=(?:но|а|просто|типа|короче)\s)", x)
    out: list[str] = []
    for b in (b.strip() for b in bits if b and b.strip()):
        if out and (len(b.split()) < 3 or len(out[-1].split()) < 3):
            out[-1] += (" " if re.match(r"(но|а|просто|типа|короче)\s", b) else ", ") + b
        else:
            out.append(b)
    return out


def _chatty(bubble: str, cfg: dict, rnd, dots_habit: bool = False) -> list[str]:
    """Один пузырь → несколько коротких, как пишет персона: без запятых, предложение — отдельное сообщение."""
    m = re.match(r"(\[\[reply_to:\d+\]\]\s*)", bubble)
    tag, body = (m.group(1), bubble[m.end():]) if m else ("", bubble)
    if SKIP_CHAT.search(body):   # списки, код, ссылки — как есть
        return [bubble]
    parts = [body]
    n = int(cfg.get("splitWords", 9) or 0)
    if n and len(body.split()) > n:   # длинное — по предложениям в отдельные сообщения
        parts = [x.strip() for x in re.split(r"(?<=[.!?])\s+(?=\S)", body) if x.strip()]
        parts = [y for x in parts for y in _clauses(x, n)]
    out = []
    for x in parts:
        if rnd() < float(cfg.get("capsChance", 0)) and STRONG.search(x) and len(x.split()) <= 5:
            x = x.upper()                                   # сильная реакция — капсом, как у персоны

        if rnd() < float(cfg.get("dropCommas", 0.9)):
            x = re.sub(r",(?=\s)", "", x)
        # точка в конце у персоны — интонация (серьёзно, холодно: «ладно.»). Оставляем её в коротком,
        # срезаем, только если модель ставит точки по привычке (почти в каждом предложении ответа)
        if cfg.get("dropEndDot", True) and re.search(r"[^.]\.$", x) and dots_habit:
            x = x[:-1]
        x = _form(x, cfg, rnd)
        if x:
            out.append(x)
    return [tag + out[0], *out[1:]] if out else [bubble]


def _form(x: str, cfg: dict, rnd) -> str:
    """Форма по цифрам персоны из экспорта (сборщик кладёт их в style.chat), а не по привычке модели:
    lowerStart — доля реплик с маленькой буквы (0.75 → 3 из 4); emojiKeep — доля эмодзи внутри текста, которые оставить
    (реплика из одних эмодзи — как есть). Смысл и слова не трогаются."""
    keep = cfg.get("emojiKeep")
    if keep is not None and re.search(r"[а-яёa-z]", x, re.I) and EMOJI.search(x) and rnd() >= float(keep):
        x = re.sub(r"\s{2,}", " ", EMOJI.sub("", x)).strip()
    low = cfg.get("lowerStart")
    m = re.match(r"([А-ЯЁA-Zа-яёa-z])([а-яёa-z]|\s|$)", x)      # первое слово — обычное (не КАПС и не аббревиатура)
    if low is not None and m:
        x = (x[0].lower() if rnd() < float(low) else x[0].upper()) + x[1:]
    return x


ECHO_SEC = 180


@hook("outgoing", order=62)
def emoji_repeat(ctx, text: str) -> str:
    """Одно и то же эмодзи не чаще style.chat.emojiRepeat раз на последние style.chat.emojiWindow (10) сообщений
    персоны в этом чате (вместе с этим ответом) — лишнее срезается; пузырь из одних эмодзи остаётся как есть. Нет ключа —
    выключено. Модель залипает на одном значке и ставит его почти в каждое сообщение — у человека так не бывает."""
    cfg = (ctx.cfg.get("style", {}) or {}).get("chat") or {}
    cap = int(cfg.get("emojiRepeat") or 0)
    if not text or not cap:
        return text
    win = int(cfg.get("emojiWindow") or 10)
    rows = [r[0] or "" for r in ctx.db.conn.execute(
        "SELECT text FROM messages WHERE chat_id=? AND direction='out' ORDER BY ts DESC, id DESC LIMIT ?", (ctx.chat_id, win))]
    seen: dict[str, int] = {}
    for r in rows:
        for e in set(EMOJI.findall(r)):
            seen[e] = seen.get(e, 0) + 1
    out = []
    for b in re.split(r"\n\s*\n", text):
        if re.search(r"[а-яёa-z]", b, re.I):
            for e in dict.fromkeys(EMOJI.findall(b)):
                if seen.get(e, 0) >= cap:
                    b = re.sub(r"[ \t]{2,}", " ", b.replace(e, "")).strip()
                else:
                    seen[e] = seen.get(e, 0) + 1
        if b.strip():
            out.append(b)
    return "\n\n".join(out)


@hook("outgoing", order=63)
def stray_latin(ctx, text: str) -> str | None:
    """Собеседник пишет кириллицей, а пузырь — одна латиница («Ready.», «Sure»): модель соскочила на другой язык. Такой
    пузырь не уходит, кроме слов из style.chat.latinOk (ok, lol…) и ссылок. Нет ключа — выключено."""
    ok = (((ctx.cfg.get("style", {}) or {}).get("chat") or {}).get("latinOk"))
    if not text or ok is None or "```" in text:      # код — латиница по делу (попросил скрипт — получил скрипт целиком)
        return text
    row = ctx.db.conn.execute("SELECT text FROM messages WHERE chat_id=? AND direction='in' ORDER BY ts DESC, id DESC "
                              "LIMIT 1", (ctx.chat_id,)).fetchone()
    his = (row[0] or "") if row else ""
    if len(re.findall(r"[а-яё]", his, re.I)) <= len(re.findall(r"[a-z]", his, re.I)):
        return text
    allow = {w.lower() for w in ok}
    formula = lambda b: re.search(r"\d", b) and re.search(r"[=+*/<>]", b)      # «oct 31 = dec 25» — формула, не язык
    stray = lambda b: (re.search(r"[a-z]", b, re.I) and not re.search(r"[а-яё]|https?://|\[\[", b, re.I)
                       and not formula(b) and not set(re.findall(r"[a-z']+", b.lower())) <= allow)
    bubbles = [b for b in re.split(r"\n\s*\n", text) if b.strip()]
    keep = [b for b in bubbles if not stray(b)]
    if len(keep) == len(bubbles):
        return text
    ctx.db.event("suppressed", what="latin", text=" / ".join(b for b in bubbles if stray(b))[:200])
    if not keep:
        ctx.report["redo"] = "written not in the other person's language — answer in their language"   # весь ответ не на языке чата — движок переспросит раз
    return "\n\n".join(keep) or None


GREET = re.compile(r"^(?:прив\w*|хай|hi+|hey+|hello|здаров\w*|здравствуй\w*|салют|доброе(?:\s+утр\w*)?|"
                   r"добр(?:ый|ого)(?:\s+(?:день|дня|вечер\w*))?|доброй\s+ночи|спокойной(?:\s+ночи)?|сладких(?:\s+снов)?|"
                   r"утречк\w*|good\s+(?:morning|night)|morning|night|пока\w*|bye|споки\w*|ночки)$")


FILLER = {"значит", "говоришь", "говорит", "да", "ну", "так", "вот", "ага", "ох", "же", "то", "и", "а", "уже", "типо",
          "типа", "say", "so", "huh", "oh"}


QUOTE_TAG = re.compile(r"\[\[reply_to(?::\d+|_current)\]\]\s*")
YESNO = {"да", "нет", "ага", "ок", "окей", "угу", "неа", "yes", "no", "ok", "okay",
         "что", "как", "когда", "где", "куда", "зачем", "почему", "кто", "какой", "какая", "какое", "какие", "сколько",
         "чего", "чё", "че", "what", "how", "when", "where", "why", "who"}   # короткий ответ или уточнение «как?» — не эхо


def _words(s: str) -> list[str]:
    return re.findall(r"[а-яёa-z]+", (s or "").lower().replace("ё", "е"))


def _contiguous(mine: list[str], his: list[str]) -> bool:
    """Её слова (по началу слова) идут подряд в его сообщении."""
    key = lambda w: w if len(w) < 4 else w[:4]
    m, h = [key(w) for w in mine], [key(w) for w in his]
    return bool(m) and any(h[i:i + len(m)] == m for i in range(len(h) - len(m) + 1))


@hook("outgoing", order=65)
def no_parrot(ctx, text: str) -> str | None:
    """Эхо фразы собеседника первым пузырём («хочу больше» → «Больше значит»): короткий (до 4 слов) первый пузырь, все
    слова которого — из последнего сообщения собеседника (по началу слова) или связки, а за ним есть ещё пузыри, — не
    уходит. Не эхо: ответ на его вопрос (его последнее сообщение на «?», первый пузырь без «?») и одно слово без «?», которого нет у него
    в точности (другая форма корня: «напомню» на «напомни»). Последний пузырь не трогаем: ответ не должен остаться пустым. Одиночный пузырь из 1–3 слов с «?» на конце, целиком
    лежащий подряд в его последнем сообщении, которое само кончается на «?» («Зассала?» на «Или зассала?»), — эхо: заново. Метка цитаты
    [[reply_to:N]] проверку не выключает (снимается на время проверки и возвращается у прошедшего ответа)."""
    if not text or not ctx.batch:
        return text
    his = " ".join(m.text or "" for m in ctx.batch).replace("ё", "е")
    stems = {w[:4] for w in re.findall(r"[а-яеa-z]{3,}", his.lower())}
    if not stems:
        return text
    raw = [b for b in re.split(r"\n\s*\n", text) if b.strip()]
    tags = [(QUOTE_TAG.match(b.lstrip()) or [""])[0] for b in raw]          # метка в начале пузыря
    bubbles = [QUOTE_TAG.sub("", b).strip() for b in raw]
    bubbles = [b for b in bubbles if b]
    if len(bubbles) != len(raw):
        return text
    skip = lambda b: re.search(r"\[\[|\[(фото|стикер)", b)                  # служебные метки, фото, стикеры — не эхо
    words = re.findall(r"[а-яёa-z]+", bubbles[0].lower().replace("ё", "е"))
    if not bubbles[0].rstrip().endswith("?") and (ctx.batch[-1].text or "").rstrip().endswith("?"):
        return text                                # ответ на его вопрос (форма: знак вопроса), а не эхо
    if GREET.match(" ".join(words)):              # «прив» на «привет», «доброе» на «доброе утро» — приветствие, не эхо
        return text
    if len(bubbles) == 1:
        if skip(bubbles[0]):
            return text
        w = [x for x in re.findall(r"[а-яёa-z]+", bubbles[0].lower().replace("ё", "е")) if x not in FILLER and len(x) >= 3]
        parrot = len(w) >= 3 and all(x[:4] in stems for x in w)             # весь ответ — слова собеседника
        if not parrot and 1 <= len(_words(bubbles[0])) <= 3:                # короткое эхо подряд: «Зассала?» на «Или зассала?»
            mine = [x for x in _words(bubbles[0]) if x not in FILLER]
            last = ctx.batch[-1].text or ""
            hw = [x for x in _words(last) if x not in FILLER]
            ends_q = bubbles[0].rstrip().endswith("?") and last.rstrip().endswith("?")   # повтор его вопроса; иначе («Серьёзно?» на «я серьёзно») — ответ
            plain = len(mine) == len(_words(bubbles[0]))                    # со связкой («Больше значит») — уже реплика, как раньше
            parrot = ends_q and plain and any(len(x) >= 3 for x in mine) and not (len(mine) == 1 and mine[0] in YESNO) \
                and _contiguous(mine, hw)
        if parrot:
            ctx.db.event("suppressed", what="parrot", text=bubbles[0][:120])
            ctx.report["redo"] = "this just repeats their words — answer your own way: a reaction, an opinion, your own move"
            return None
        return text
    real = [w for w in words if w not in FILLER]
    if not real or len(words) > 4 or skip(bubbles[0]):
        return text
    if len(words) == 1 and not bubbles[0].rstrip().endswith("?") and words[0] not in re.findall(r"[а-яёa-z]+", his.lower()):
        return text                               # одно слово (без «?») — эхо, только если ровно это слово есть у него; «напомню» на «напомни» — ответ
    if all(w[:4] in stems for w in real if len(w) >= 3) and any(len(w) >= 3 for w in real):
        ctx.db.event("suppressed", what="parrot", text=bubbles[0][:120])
        if tags[0] and not tags[1]:                   # цитата первого пузыря переходит к следующему
            tags[1] = tags[0].strip() + " "
        return "\n\n".join(t + b for t, b in zip(tags[1:], bubbles[1:]))
    return text


def _norm(x: str) -> str:
    x = re.sub(r"\[\[reply_to:\d+\]\]", "", x.lower())
    x = re.sub(r"[^\w\s]", "", x).split()
    while x and x[0] in ("а", "и", "ну", "так", "да"):
        x = x[1:]
    return " ".join(x)


def said_recently(ctx, text: str, sec: int = ECHO_SEC) -> bool:
    """Персона это уже написала в этот чат последние sec секунд — дословно, внутри другого пузыря или почти так же."""
    from difflib import SequenceMatcher
    n = _norm(text or "")
    if not n:
        return False
    sent = [_norm(r[0] or "") for r in ctx.db.conn.execute(
        "SELECT text FROM messages WHERE chat_id=? AND direction='out' AND ts>?", (ctx.chat_id, time.time() - sec))]
    return any(s and (n == s or n in s or (len(n) >= 8 and SequenceMatcher(None, n, s).ratio() >= 0.8)) for s in sent)


@hook("outgoing", order=61)
def no_echo(ctx, text: str) -> str | None:
    """Пузырь, который персона уже отправила в этот чат последние ECHO_SEC секунд (почти слово в слово), второй раз не
    уходит. Бывает, когда пачку прервали: следующий ход пересказывает «недосказанное» вместе с уже отправленным."""
    if not text:
        return text
    from difflib import SequenceMatcher
    sent = [_norm(r[0] or "") for r in ctx.db.conn.execute(
        "SELECT text FROM messages WHERE chat_id=? AND direction='out' AND ts>?", (ctx.chat_id, time.time() - ECHO_SEC))]
    sent = [s for s in sent if s]
    if not sent:
        return text
    bubbles = [b for b in re.split(r"\n\s*\n", text) if b.strip()]
    dup = lambda b: (n := _norm(b)) and any(n == s or (len(n) >= 12 and SequenceMatcher(None, n, s).ratio() >= 0.9) for s in sent)
    keep = [b for b in bubbles if not dup(b)]
    if len(keep) == len(bubbles):
        return text
    ctx.db.event("suppressed", what="echo", text=" / ".join(b for b in bubbles if dup(b))[:200])
    return "\n\n".join(keep) or None


@hook("outgoing", order=60)
def chatty(ctx, text: str) -> str:
    cfg = (ctx.cfg.get("style", {}) or {}).get("chat")
    if not cfg or (ctx.report.get("v2") and not (ctx.cfg.get("style", {}) or {}).get("rewrite")):
        return text                                  # v2: форма — из STYLE персоны (раздел «Как выглядят мои сообщения»), не кодом
    import random
    bubbles = [b.strip() for b in re.split(r"\n\s*\n", text) if b.strip()]
    sents = [x for b in bubbles for x in re.split(r"(?<=[.!?])\s+", b) if x.strip()]
    habit = sum(1 for x in sents if re.search(r"[^.]\.$", x)) >= max(2, len(sents) / 2)
    # потолок пузырей за ход (chat.maxBubbles, 6): резать на фразы, только пока влезает — иначе 4 абзаца → 9 сообщений
    cap = int(cfg.get("maxBubbles", 6) or 0)
    out: list[str] = []
    for i, b in enumerate(bubbles):
        parts = _chatty(b, cfg, random.random, habit)
        if cap and len(parts) > 1 and len(out) + len(parts) + len(bubbles) - i - 1 > cap:
            parts = _chatty(b, {**cfg, "splitWords": 0}, random.random, habit)
        out += parts
    return "\n\n".join(out)
