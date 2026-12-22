"""Язык «мозга»: русский или английский (для англоязычной персоны и роликов).

`debug.lang` ("ru" | "en"), по умолчанию — `persona.language`. Переводится только обвязка: заголовки, гейты, кубики,
проверки, статусы, решения скриптов. Текст переписки, мысли модели и ответы персоны — как есть (они на языке чата).

Свои строки «мозга» — по ключу: `t(ctx, "checks")`. Строки, которые приходят из других модулей (гейты, кубики, решения,
метки ходов), — заменой известных фраз (`tr`): чего нет в таблице, остаётся по-русски.
"""
from __future__ import annotations

import re


def brain_lang(ctx) -> str:
    v = str(ctx.cfg.get("debug.lang") or ctx.cfg.get("persona.language") or "ru").lower()
    return "en" if v == "en" else "ru"


# --- свои строки «мозга» -------------------------------------------------------------------
T: dict[str, tuple[str, str]] = {
    "owner": ("владелец", "owner"),
    "chance": ("шанс", "chance"),
    "rolled": ("выпало", "rolled"),
    "yes": ("✅ да", "✅ yes"),
    "no": ("❌ нет", "❌ no"),
    "reason": ("⚙️ Повод: ", "⚙️ Trigger: "),
    "dice": ("🎲 Кубики хода:", "🎲 Dice this turn:"),
    "incoming": ("✉️ Пришло: ", "✉️ Got: "),
    "thought": ("💭 Мысль:", "💭 Thinking:"),
    "did": ("🔧 Действия:", "🔧 Actions:"),
    "error": ("❗ Ошибка модели: ", "❗ Model error: "),
    "result": ("🗨 Итог:", "🗨 Sent:"),
    "silent": ("🤐 Итог: ", "🤐 Result: "),
    "kept_quiet": ("молчание", "stayed quiet"),
    "no_reply": ("без ответа", "no reply"),
    "tokens": ("ток.", "tok."),
    "cache": ("кеш", "cache"),
    "th_head": ("🧠 Мысль хода:", "🧠 Turn thought:"),
    "th_failed": ("🧠 сбой шага «подумать»: мысли нет", "🧠 the think step failed: no thought"),
    "th_other": ("слышит", "heard"),
    "th_feel": ("чувствует", "feels"),
    "th_want": ("хочет", "wants"),
    "th_form": ("форма · длина", "form · length"),
    "th_worth": ("стоит отправлять: {n}/10", "worth sending: {n}/10"),
    "th_floor": ("ниже порога группы {n}", "below the group threshold {n}"),
    "th_reply_to": ("отвечает на", "replies to"),
    "th_answer": ("ответ на", "answers"),
    "th_need": ("инструменты", "tools"),
    "th_task": ("задача", "task"),
    "th_serious": ("серьёзно", "serious"),
    "th_use": ("использует", "uses"),
    "th_scene": ("сцена", "scene"),
    "th_facts": ("факты", "facts"),
    "u_think": ("мысль", "thought"),
    "u_say": ("сказать", "say"),
    "u_sum": ("мысль + сказать", "thought + say"),
    "cont": ("(продолжение {i}/{n})", "(continued {i}/{n})"),
    "more": ("… ещё {n} знаков, полностью — python -m tools.brain", "… {n} more characters, in full — python -m tools.brain"),
    "u_none": ("не было", "none"),
    "compacted": ("🧹 Память разговора сжата: старая часть ({n} сообщ.) заменена кратким пересказом.",
                  "🧹 Chat memory compacted: the old part ({n} msgs) was replaced with a short summary."),
    "checks": ("🔍 Проверки:", "🔍 Checks:"),
    "gates": ("✓ гейты: ", "✓ gates: "),
    "rules": ("правил по ситуации: {n}", "situational rules: {n}"),
    "lore": ("факты", "facts"),
    "hints": ("📎 подсказки: ", "📎 hints: "),
    "none": ("нет", "none"),
    "flags": ("🚩 флаги: ", "🚩 flags: "),
    "own_on_screen": ("свои сообщения на скрине", "the persona's own messages on the screenshot"),
    "not_found": ("❌ не найдены", "❌ not found"),
    "timeline": ("⏱ Как это выглядело в Telegram:", "⏱ How it looked in Telegram:"),
    "sec": ("с", "s"),
    "lang": ("🌐 язык чата: {lang}", "🌐 chat language: {lang}"),
    "digest": ("🎲 Решения скриптов {a}–{b}", "🎲 Script decisions {a}–{b}"),
    "did_n": ("✅ сделано {n}", "✅ did {n}"),
    "didnt": ("не было", "didn't"),
    "why_not": ("почему нет", "why not"),
    "on_way": ("по пути", "along the way"),
    # инструменты
    "t_sticker": ("стикер: «{x}»", "sticker: “{x}”"),
    "t_react": ("реакция {x}", "reaction {x}"),
    "t_voice": ("голосовое{mood}: «{x}»", "voice message{mood}: “{x}”"),
    "t_forward": ("переслано сообщение {who}: «{x}»", "forwarded {who}'s message: “{x}”"),
    "t_media": ("фото/видео: {x}", "photo/video: {x}"),
    "t_save": ("сохранено в галерею: {x}", "saved to gallery: {x}"),
    "t_avatar": ("новая ава: {x}", "changed avatar: {x}"),
    "t_busy": ("занятость {m} мин: {x}", "busy for {m} min: {x}"),
    "t_free": ("занятость снята", "free again"),
    "t_sleep": ("сон (подъём {x})", "went to sleep (wakes {x})"),
    "t_wake": ("подъём", "woke up"),
    "t_yandere": ("яндере: {x}", "yandere: {x}"),
    "on": ("вкл", "on"),
    "off": ("выкл", "off"),
    "t_memory": ("ищет в памяти: «{x}»", "searching memory: “{x}”"),
}

# таймлайн статусов
STATUS: dict[str, tuple[str, str]] = {
    "online": ("🟢 в сети", "🟢 online"), "offline": ("⚪ не в сети", "⚪ went offline"),
    "read": ("👁 прочитано", "👁 read"),
    "typing": ("⌨️ печатает {sec} с", "⌨️ typing {sec}s"),
    "record_voice": ("🎤 запись голосового {sec} с", "🎤 recording voice {sec}s"),
    "upload_photo": ("🖼 выбор фото {sec} с", "🖼 picking a photo {sec}s"),
    "upload_video": ("🎞 выбор видео {sec} с", "🎞 picking a video {sec}s"),
    "choose_sticker": ("🧸 выбор стикера/гифки {sec} с", "🧸 picking a sticker/GIF {sec}s"),
    "sent": ("💬 отправлено ({n} симв.)", "💬 sent ({n} chars)"),
    "sent_voice": ("🎤 голосовое отправлено ({sec} с)", "🎤 sent a voice message ({sec}s)"),
    "his_online": ("🟢 собеседник в сети", "🟢 they're online"), "his_offline": ("⚪ собеседник вышел", "⚪ they went offline"),
    "his_typing": ("✍️ собеседник печатает", "✍️ they're typing"),
}


def t(ctx, key: str, **kw) -> str:
    ru, en = T[key]
    s = en if brain_lang(ctx) == "en" else ru
    return s.format(**kw) if kw else s


def status(ctx, key: str) -> str:
    return STATUS[key][1 if brain_lang(ctx) == "en" else 0]


# --- чужие строки: гейты, кубики, решения, метки ходов ------------------------------------------
# Длинные фразы — раньше коротких (иначе «шанс» съест кусок «шанс 65%» до того, как сработает целая фраза).
PHRASES: list[tuple[str, str]] = [
    # метки ходов и фоновых задач
    ("Начать разговор", "Start a chat"), ("начать разговор", "start a chat"), ("начинает разговор", "starts a chat"),
    ("Продолжить затихший разговор", "Pick up a quiet chat"), ("продолжить затихший разговор", "pick up a quiet chat"),
    ("продолжает разговор", "keeps the chat going"),
    ("Пинок за неотвеченный вопрос", "Nudge about an unanswered question"), ("пинок", "nudge"),
    ("«Печатает» без сообщения", "“Typing…” with no message"), ("«печатает» без сообщения", "“typing…” with no message"),
    ("Ответ после занятости", "Reply after being busy"), ("ответ после занятости", "reply after being busy"),
    ("Рассказать про другие чаты", "Gossip about other chats"),
    ("Пост в группу", "Post in a group"), ("пост в группу", "post in a group"),
    ("Обида: игнорит в личке, а в группе пишет", "Grudge: ignores the DM but posts in the group"),
    ("написать кому-то из контактов", "text someone from contacts"), ("первое сообщение", "first message"),
    # гейты
    ("Спит (подъём ~", "Asleep (wakes ~"), ("по времени собеседника): болтовня заглушена", "their time): small talk muted"),
    ("засыпает — на последнее сообщение ещё ответит, сонно", "falling asleep — will still answer the last message, sleepily"),
    ("спит, но важное — ответит сонно", "asleep, but it's important — will reply sleepily"),
    ("Придержано занятостью", "Held back — busy"), ("ответит в «минутку»", "will reply in a “sec”"),
    ("Прошло сквозь занятость", "Got through while busy"),
    ("Группа: молчит — спит", "Group: silent — asleep"), ("позвали — ответит утром", "called — will reply in the morning"),
    ("Группа: молчит — читает", "Group: silent — just reading"),
    ("Группа: молчит — не к персоне и сказать нечего", "Group: silent — not addressed, nothing to add"),
    ("Группа: говорит — позвали по имени / ответили на сообщение персоны", "Group: speaks — called by name / replied to the persona"),
    ("Группа: говорит — кинули скрин переписки персоны", "Group: speaks — someone posted a screenshot of the persona's chat"),
    ("Группа: говорит — по контексту обращаются к персоне", "Group: speaks — context says it's for the persona"),
    ("Группа: вклинится — есть что сказать по теме", "Group: will jump in — has something to say"),
    ("Группа: говорит —", "Group: speaks —"),
    ("игнорит личку, а тут пишет", "ignores the DM but posts here"),
    ("Слишком частая переписка", "Chatting too fast"), ("пауза, ответит позже", "taking a pause, will reply later"),
    ("ответов за 10 мин", "replies in 10 min"), ("Лимит: уже", "Limit: already"),
    ("ответов в этом чате за час — молчит", "replies in this chat this hour — silent"),
    ("Не отвечает:", "Not replying:"), ("— достал(а)", "— got annoying"),
    ("Пасхалка", "Easter egg"),
    # кубики хода
    ("собеседник про своё/про чувства → без «коротко», без злого мата", "they're sharing something personal → no “keep it short”, no mean swearing"),
    ("стикер собеседника", "their sticker"),
    ("короткое на короткое", "short for short"), ("ответ в 1–3 слова", "1–3 word reply"),
    ("реакция/стикер/текст", "reaction/sticker/text"), ("просто текст", "just text"),
    ("стикер в ответ на стикер", "sticker for a sticker"), ("можно реакцию", "reaction allowed"),
    ("можно стикер", "sticker allowed"), ("яндере: стикер", "yandere: sticker"), ("яндере: своё фото", "yandere: own photo"),
    ("своё фото", "own photo"), ("голосовое", "voice"), ("реакция", "reaction"), ("стикер", "sticker"), ("мем", "meme"),
    ("в яндере", "in yandere"),
    ("на мем/картинку — только реакцией/стикером", "meme/picture → reaction/sticker only"),
    ("мем в тему", "on-topic meme"), ("совпало слов", "words matched"),
    ("реплай на что-то выше", "reply to something earlier"),
    ("реплай: пришло", "reply: got"), ("сообщ. подряд → с номерами", "msgs in a row → numbered"),
    ("группа: решение по контексту", "group: decided from context"),
    ("мат", "swearing"), ("злой", "mean"),
    # решения и причины
    ("кубик не выпал", "dice said no"), ("тихие часы", "quiet hours"), ("дневной лимит", "daily limit"),
    ("вопрос устарел", "question went stale"), ("попрощались", "said goodbye"),
    ("просили потише / обещано молчать", "asked for quiet / promised to be quiet"),
    ("сообщения подряд без ответа", "messages in a row unanswered"), ("сообщений подряд без ответа", "messages in a row unanswered"),
    ("сообщений без ответа", "messages unanswered"), ("ждёт ответа", "waiting for a reply"), ("хватит", "enough"),
    ("без ответа — следующее не раньше, чем через", "unanswered — next one no sooner than"), ("ч после последнего", "h after the last one"),
    ("недавно уже было", "wrote recently"), ("после сна — сообщение", "woke up and wrote"), ("повод:", "trigger:"),
    ("ответа так и нет — обида", "still no reply — hurt"), ("тишина посреди сцены — зов", "went quiet mid-scene — called out"),
    ("обещано к", "promised by"), ("напоминание", "reminder"), ("по плану занято", "busy by plan"),
    ("решено не поднимать", "decided not to bring it up"), ("без пинка", "no nudge"),
    ("продолжение", "kept going"),
    ("ответ на накопившееся", "replied to the backlog"), ("обида: не отвечает", "hurt: no reply for"),
    ("может рассказать про", "may tell about"), ("осмотр молча", "looked around silently"), ("осмотр", "looked around"),
    ("без сообщения", "no message"),
    ("свободных людей", "free people"), ("групп, где можно", "groups allowed"), ("тишина", "silence"),
    ("окно", "window"), ("шанс", "chance"), ("выпало", "rolled"), ("мин", "min"),
    ("ответ был короткий", "the reply was short"), ("занято", "busy"), ("спит", "asleep"),
]
_RX = [(re.compile(re.escape(ru)), en) for ru, en in PHRASES]


def tr(ctx, s: str) -> str:
    """Известные русские фразы обвязки → английский (если «мозг» на английском)."""
    if not s or brain_lang(ctx) != "en":
        return s
    for rx, en in _RX:
        s = rx.sub(en, s)
    return s


def tr_head(ctx, s: str) -> str:
    """Сообщение другого модуля («🌦 Настроение: …»): переводим только заголовок до первого «:», текст — как есть."""
    if brain_lang(ctx) != "en":
        return s
    head, sep, rest = s.partition(":")
    if not sep:
        return s
    for ru, en in HEADS.items():
        if head.startswith(ru):
            return en + head[len(ru):] + sep + rest
    return s


HEADS = {"🌦 Настроение": "🌦 Mood", "📓 Дневник": "📓 Journal", "🌙 Ночная память": "🌙 Nightly memory",
         "📒 Записная книжка": "📒 Notebook", "😂 Юмор": "😂 Humor", "🖼 Мем упомянут, но не отправлен — дослан": "🖼 Mentioned a meme but didn't send it — sent it now",
         "🚫 Игнор": "🚫 Ignoring", "⛔ Блок": "⛔ Blocked"}


# Пульт (меню в боте «мозг») — по-английски прямо в коде (core/debug/panel.py, экраны плагинов), без таблицы замен.
