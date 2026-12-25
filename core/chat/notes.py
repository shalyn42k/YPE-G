"""Пометки к ходу (скрытые, в стиле персоны — короткие фразы в квадратных скобках, без мета-чек-листов).

Проверено на A/B: чек-лист «ПЕРЕД ОТВЕТОМ: 1) 2) 3)» переключал модель в режим ассистента; обычные пометки — нет.
"""
from __future__ import annotations

import random
import re
import time

from app.skills import hook
from core.chat.voice import manner as voice_manner
from core.core.examples import examples, quoted
from core.life import state as S

STOP_EN = {"because", "really", "though", "people", "something", "nothing", "anything", "everything", "should", "little",
           "pretty", "before", "thinking", "actually", "probably", "already", "anyway", "honestly", "literally", "minutes"}
STOP = {"вообще", "просто", "сейчас", "потому", "только", "сегодня", "значит", "нормально", "тогда", "короче",
        "может", "вообще-то", "ничего", "почему", "кстати", "конечно", "давай", "ладно"}
# собеседник про чувства или что-то личное из жизни — тут персона не отбивается сухо и не огрызается.
# Узко: replay 200 показал, что широкое «я/мне/у нас» ловит треть ходов и делает персону болтливой.
FEEL = re.compile(r"грустн|страшн|скучаю|скучал|обидн|хуёво мне|хуево мне|мне плохо|устал|боюсь|в детстве|мечта|мечтаю|"
                  r"люблю тебя|понравил|переживаю|одиноко|не дарят|не покупал", re.I)


def personal(text: str) -> bool:
    """Собеседник про чувства или личное из жизни (а не просто болтает, спрашивает или подкалывает)."""
    return bool(FEEL.search((text or "").strip()))


QUESTION = re.compile(r"\?|\b(что|чё|чо|как|почему|зачем|кто|где|когда|какой|какая|какие|сколько|расскажи|ответь)\b", re.I)



@hook("notes", order=5, guest=True)
def status(ctx, topic):
    tzh, tzm = ctx.their_tz, S.her_tz(ctx)
    if ctx.is_foreign_chat:                       # no name, city or clock of the owner
        return (f"[Now for them it is {S.hm(tzh)}, {S.weekday(tzh)}; for you ({ctx.cfg.get('persona.city') or 'your place'}) "
                f"{S.hm(tzm)}.]")
    hh, hm_ = S.hour_in(tzh), S.hour_in(tzm)
    d = ((hm_ - hh) % 24 + 24) % 24
    who, mine = ctx.cfg.get("owner.city") or "their place", ctx.cfg.get("persona.city") or "your place"
    name = S.owner_name(ctx)
    diff = f" — your time is {d} h AHEAD (their 5 am = your {(5 + d) % 24})" if d else ""
    return (f"[Now for {name} ({who}) it is {S.hm(tzh)}, {S.weekday(tzh)}; for you ({mine}) {S.hm(tzm)}{diff}.]")


@hook("notes", order=8)
def recap(ctx, topic):
    """В первых ходах дня — что было вчера и сегодня раньше (резюме из дневника персоны memory/<день>.md)."""
    if not ctx.is_owner or ctx.is_group or len(ctx.db.history(ctx.chat_id)) >= 12:
        return None
    tz = S.his_tz(ctx)
    out = []
    for label, ts in (("Yesterday", time.time() - 86400), ("Earlier today", time.time())):
        day = S.day(tz, ts)
        doc = ctx.persona.doc(f"memory/{day}.md")
        if not doc:
            continue
        m = re.search(r"## Резюме дня(.*?)(\n## |\Z)", doc.body, re.S)
        body = (m.group(1) if m else doc.body).strip()[:1600]
        if body:
            out.append(f"{label} ({day}):\n{body}")
    if not out:
        return None
    return ("[What happened recently — you remember it. What you already found out, do not ask again or retell to the "
            "owner. What is not here and you do not remember exactly — do not invent: search (memory_search) or say you "
            "do not remember.\n"
            + "\n".join(out) + "]")


SHARE = {"voice": 0.05, "photo": 0.05, "meme": 0.07}   # доли ходов: сама голосовое / своё фото / мем (behavior.share)


def share_cfg(ctx) -> dict:
    return {**SHARE, **{k: float(v) for k, v in (ctx.cfg.get("behavior.share") or {}).items() if k in SHARE}}


@hook("notes", order=40, guest=True)
def dice(ctx, topic):
    """Кубики хода: короткое на короткое, реакция/стикер/голос/текст, реплаи, повторы словечек."""
    if ctx.service or not ctx.batch or S.asleep(ctx.db):
        return None
    out = []
    own = ctx.text.strip()
    soft = personal(own)
    if soft:
        ctx.dice("собеседник про своё/про чувства → без «коротко», без злого мата")
        out.append("[They are talking about something personal / what they feel. Answer as briefly as you write (1–2 "
                   "bubbles), but not dry and not rude: pick it up, something similar of yours in two words, or a "
                   "question. No mockery and no jab in reply to something personal.]")
    # сцена близости идёт: длину и темп ведут подсказки сцены (по фазе); «короткое на короткое» и «1–3 слова» тут
    # обрывают персону на полуслове — она замолкает и ждёт, а в сцене персона ведёт
    from core.chat.gallery import hot
    scene = hot(ctx)
    if scene:
        ctx.dice("идёт сцена → без «коротко» и «1–3 слова»")
    # короткое на короткое
    if len(own) <= 20 and "?" not in own and not soft and not scene:
        r = random.random()
        ctx.dice(f"короткое на короткое: шанс 65% · выпало {r * 100:.0f} → {'✅' if r < 0.65 else '❌'}")
        if r < 0.65:
            out.append("[They answered briefly. Answer with one short message (or only a reaction) — no additions, no new story, no question.]")
    # ритм персоны: доля ответов в 1–3 слова и мат на эмоциях (частоты — из статистики её переписки, behavior.voice)
    v = ctx.cfg.get("behavior.voice") or {}
    if (not QUESTION.search(own) or len(own) <= 20) and not soft and not scene:
        r1 = random.random()
        ch = float(v.get("tinyReply", 0))
        if ch:
            ctx.dice(f"ответ в 1–3 слова: шанс {ch * 100:.0f}% · выпало {r1 * 100:.0f} → {'✅' if r1 < ch else '❌'}")
            if r1 < ch:
                out.append("[This time answer very briefly — 1–3 words, one message (as you usually do: " + quoted(ctx, "коротко") + "), no question.]")
    mat = examples(ctx, "мат")
    if mat and float(v.get("mat", 0)):
        from core.life.mood import mat_chance
        r2 = random.random()
        ch, state = mat_chance(ctx, float(v["mat"]))
        if soft:
            ch, state = ch * 0.5, "мягко"
        ctx.dice(f"мат ({state}): шанс {ch * 100:.0f}% · выпало {r2 * 100:.0f} → {'✅' if r2 < ch else '❌'}")
        if r2 < ch and state == "злая":
            out.append(f"[You are on edge today — out of emotion you swear more ({', '.join(mat[:6])}). Swearing is about what "
                       "annoys you (the situation, life, the owner — only if they really are to blame), not at them for an "
                       "ordinary message.]")
        elif r2 < ch:
            out.append(f"[You swear out of emotion, the way you usually talk — {', '.join(mat[:6])}. If there is an emotion, say "
                       "it with swearing, naturally, not forced; swearing for expression, not to be rude to them.]")
    # чем ответить
    r = random.random()
    his_sticker = any(m.media and m.media[0].kind == "sticker" for m in ctx.batch)
    his_q = bool(QUESTION.search(own))
    yand = "yandere" in (ctx.report.get("flags") or ())   # флаг ставит плагин yandere (если включён)
    guest = not ctx.is_owner
    last_id = ctx.last.msg_id if ctx.last else None
    sh = share_cfg(ctx)
    has_me = not ctx.is_foreign_chat                        # her photos go to the owner's private chat only
    me_hit = on_topic_me(ctx, own) if has_me else None      # своё фото / мем — только если есть что-то про то, о чём собеседник
    meme_hit = on_topic_meme(ctx, own)
    has_me, has_memes = bool(me_hit), bool(meme_hit)
    if yand and not his_sticker and r < 0.45:
        if r < 0.25 or ctx.is_foreign_chat:
            out.append("[You are in a yandere mood: this time answer with a STICKER instead of text (sticker_send, about: obsessive/possessive/\"you're mine\"/hurt — as fits) and reply NO_REPLY. No questions.]")
            pick = "яндере: стикер"
        else:
            out.append("[You are in a yandere mood: this time answer with a PHOTO OF YOURSELF (media_send kind \"me\", query by mood) with a couple of words or none — it is your weapon. No questioning.]")
            pick = "яндере: своё фото"
    elif his_sticker and r < 0.75:
        out.append("[They sent a sticker — answer with a STICKER too, on topic (sticker_send, about: what you want to answer to their sticker). Usually only the sticker, no text (then NO_REPLY), sometimes + a couple of words.]")
        pick = "стикер в ответ на стикер"
    elif r < 0.10:
        out.append(f"[This time you may put a reaction (react_message, message_id {last_id or 0}) on their message — if it fits. No sticker.]")
        pick = "можно реакцию"
    elif r < 0.22:
        out.append("[They asked — answer in words; a sticker may go with the answer, not instead of it.]" if his_q else
                   ("[This time, if it fits, answer with a gif (gif_send — any from Telegram, by meaning) — instead of text (then NO_REPLY) or a gif + a couple of words. No reaction.]"
                    if random.random() < 0.1 else
                    "[This time, if it fits, answer with a sticker (sticker_send with about) — instead of text (then NO_REPLY) or a sticker + a couple of words. No reaction.]"))
        pick = "можно стикер"
    elif r < 0.22 + sh["voice"] and not guest and not his_q and ctx.cfg.get("voice.ttsUrl"):   # без TTS голосовых нет
        out.append("[This time answer with a VOICE MESSAGE instead of text (voice_send, mood to match): too lazy to type / "
                   "emotional / faster that way. As if out loud. After the voice message add nothing (NO_REPLY). Only if "
                   "the conversation is heavy or serious right now — then in text.]")
        if m := voice_manner(ctx):
            out.append(m)
        pick = "голосовое"
    elif r < 0.22 + sh["voice"] + sh["photo"] and not ctx.is_group and has_me and not his_q:
        out.append(f"[If it fits — show yourself: you have a photo of yourself for this: «{me_hit}» (media_send kind \"me\", "
                   "query — a couple of words from it) + a couple of words or none. Do not announce it, just send it. Off "
                   "topic of what they said, or the conversation is serious — do not send, answer in words.]")
        pick = "своё фото"
    elif r < 0.22 + sh["voice"] + sh["photo"] + sh["meme"] and has_memes and not his_q:
        out.append(f"[Memes from your collection for this moment: {meme_hit}. If one of them is a real reaction to what "
                   "they said (funny right now), send it (media_send kind \"meme\", id) — instead of an answer or with a "
                   "couple of words. None fits — do not send, answer in words.]")
        pick = "мем"
    else:
        pick = "просто текст"
    edges = (22 + sh["voice"] * 100, 22 + (sh["voice"] + sh["photo"]) * 100, 22 + (sh["voice"] + sh["photo"] + sh["meme"]) * 100)
    ctx.dice(f"реакция/стикер/текст: выпало {r * 100:.0f} → {pick}"
             + (" (в яндере: <25 стикер, <45 фото)" if yand else " (стикер собеседника: <75 стикер)" if his_sticker else
                " (<10 реакция, <22 стикер, <%.0f голосовое, <%.0f своё фото, <%.0f мем)" % edges))
    # реплаи: номера последних сообщений собеседника
    if not ctx.is_group:
        rows = ctx.db.recent_messages(ctx.chat_id, 20)
        last_her = max((x["ts"] for x in rows if x["direction"] == "out"), default=0)
        his = [x for x in rows if x["direction"] == "in" and x["tg_id"]]
        fresh = [x for x in his if x["ts"] > last_her]
        older = [x for x in his if x["ts"] <= last_her][-3:]
        rr = random.random()
        # собеседник написал, пока персона дописывала прошлое, — её пузыри ушли ПОСЛЕ его сообщения: без цитаты ответ «в конце» непонятно к чему
        mine = {m.msg_id for m in ctx.batch if m.msg_id}
        buried = [x for x in his if x["tg_id"] in mine and x["ts"] < last_her]
        if buried:
            b = buried[-1]
            out.append(f"[They wrote «{' '.join(b['text'].split())[:60]}» (#{b['tg_id']}) while you were finishing your "
                       f"previous reply — your messages went after it. Answering it, start the first bubble with "
                       f"[[reply_to:{b['tg_id']}]] (double square brackets, as is), so it is clear what you answer.]")
            ctx.dice(f"реплай: его сообщение #{b['tg_id']} ушло вверх под пузырями персоны → цитата")
        elif len(fresh) >= 2 or (older and rr < 0.2):
            lst = (fresh if len(fresh) >= 2 else older + fresh)[-5:]
            ids = ", ".join(f"{x['tg_id']} «{' '.join(x['text'].split())[:60]}»" for x in lst)
            out.append(f"[Their latest messages: {ids}. When you answer a specific one (especially not the very last, or "
                       f"something higher up) — start that bubble with a mark like [[reply_to:{lst[-1]['tg_id']}]] (with "
                       "the right number, exactly in this form — double square brackets), as a quote in Telegram. Not on "
                       "every bubble.]")
            ctx.dice(f"реплай: пришло {len(fresh)} сообщ. подряд → с номерами" if len(fresh) >= 2
                     else f"реплай на что-то выше: шанс 20% · выпало {rr * 100:.0f} → ✅")
        elif older:
            ctx.dice(f"реплай на что-то выше: шанс 20% · выпало {rr * 100:.0f} → ❌")
    # словечки, которые персона уже повторяла за 20 ч
    cnt: dict[str, int] = {}
    here = (" AND chat_id=?", (ctx.chat_id,)) if ctx.is_foreign_chat else ("", ())   # other chats' words stay there
    for x in ctx.db.conn.execute("SELECT text FROM messages WHERE direction='out' AND ts>?" + here[0],
                                 (time.time() - 20 * 3600, *here[1])):
        t = (x["text"] or "").lower()
        if t.startswith("["):
            continue
        keys = {w for w in re.findall(r"[а-яё-]{6,}|[a-z'-]{6,}", t) if w not in STOP and w not in STOP_EN}
        short = " ".join(re.findall(r"[\wё']+", t))
        if 2 <= len(short.split()) <= 3:
            keys.add(short)                      # короткая фраза-ответ целиком: «you first», «ну такое»
        for w in keys:
            cnt[w] = cnt.get(w, 0) + 1
    rep = [f"«{w}»" if " " in w else w for w, n in sorted(cnt.items(), key=lambda kv: -kv[1]) if n >= 2][:8]
    if rep:
        out.append(f"[You have already said several times today: {', '.join(rep)} — do not repeat these words, say it differently.]")
    if mine := recent_mine(ctx):
        out.append("[What you already wrote here recently: " + " / ".join(f"«{t}»" for t in mine) +
                   ". Repeat neither these phrases nor the same thought: what you already said (where you are, what you "
                   "are busy with, what you want from them) — they know it. Move the conversation on.]")
    return "\n".join(out) or None


@hook("notes", order=41, guest=True)
def asked_before(ctx, topic):
    """Вопросы персоны и ответы собеседника — и в обычном ходе, и когда персона сама подхватывает тишину (там кубиков
    нет)."""
    if ctx.is_group or S.asleep(ctx.db):
        return None
    out = []
    if asked := her_questions(ctx):
        out.append("[You already asked them here: " + "; ".join(asked) + ". Do not ask again, not this and not the same in "
                   "other words — the answer is above, keep it in mind (what they said is how it is). Do not add a question "
                   "at the end \"to keep the conversation going\" if there is really nothing to ask: you can just answer.]")
    if ctx.is_owner:
        out.append("[Do not explain what you are doing and why, and do not describe your surroundings every turn — where "
                   "you are and what is around was already said, enough. Living people do not write like that: they react "
                   "to the other person and say their own thing, without footnotes about themselves.]")
    if ctx.batch:
        out.append("[First — your reaction to what caught you in their message (how it felt: surprised, hurt, laughing, "
                   "confused), then the rest. If they are sad or feel bad — first them, yourself later. Do not invent "
                   "people, names and details that are not in your memory or the chat: being alive is reacting, not "
                   "details. Not a ready-made joke, but what you would really answer.]")
    return "\n".join(out) or None


# разговор про то, как персона выглядит / во что одета / где она — тут своё фото к месту, даже без совпадения слов
LOOK = re.compile(r"покажи|скинь|кинь фот|фотк|селфи|как выглядишь|как ты выглядишь|наряд|одел(?:ась|ся)|одета?\b|причёс|причес|"
                  r"волос|макияж|накрасил|грим|образ|красив|страшн[аяо]?|в зеркал|что на тебе|где ты|чем занят", re.I)


def _context(ctx, n: int = 6) -> str:
    """Последние реплики чата (обе стороны) — тема момента шире, чем одно сообщение собеседника."""
    rows = ctx.db.recent_messages(ctx.chat_id, n)
    return " ".join((r["text"] or "") for r in rows if not (r["text"] or "").startswith("["))


def item_chars(ctx) -> int:
    """Защитный предел на один мем или описание фото во входе модели (`chat.v2.noteItemChars`, 2000): режется только
    очень длинное, не обычный текст."""
    v = ctx.cfg.get("chat.v2.noteItemChars", 2000)
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or v in (float("inf"), float("-inf")) or int(v) < 1:
        return 2000                                  # 0, negative, not a number, bool, inf, NaN: the default
    return int(v)


def cut_item(ctx, s: str) -> str:
    n = item_chars(ctx)
    return s if len(s) <= n else s[:n].rstrip() + "…"


def on_topic_me(ctx, text: str) -> str | None:
    """Фото персоны к месту: разговор про её вид/наряд/где она — любое свежее; иначе фото, в описании которого есть
    слова из сообщения собеседника или последних реплик. Ничего не подходит — None (фото было бы невпопад)."""
    from core.chat.gallery import _best, _stems, flirting
    private_ok = ctx.is_owner and not ctx.is_group
    pool = [i for i in (ctx.db.get("gallery", {}) or {}).get("items", []) if i.get("kind") == "me" and i.get("description")
            and (private_ok or not i.get("private")) and (not i.get("flirt") or flirting(ctx))]
    if not pool:
        return None
    if LOOK.search(text or ""):
        pool.sort(key=lambda i: i.get("lastSent") or "")
        return cut_item(ctx, random.choice(pool[:max(1, len(pool) // 3)])["description"])
    for q in (text, _context(ctx)):
        words = _stems(q)
        if words:
            best, hits = _best(pool, words)
            if best:
                return cut_item(ctx, random.choice(hits)["description"])
    return None


def on_topic_meme(ctx, text: str, k: int = 3) -> str | None:
    """До k мемов из коллекции под момент: по словам сообщения собеседника (вес 2) и последних реплик (вес 1) — в
    описании, надписи, шутке и тегах. Ещё не кинутые в этот чат. Модель сама выбирает, смешно ли к месту, или не кидает."""
    from core.chat.memes import _hay, _stems, candidates
    _, rows = candidates(ctx, "", True, ctx.chat_id, False)
    his, ctxw = set(_stems(text)), set(_stems(_context(ctx))) - set(_stems(text))
    if not rows or not (his or ctxw):
        return None
    def score(r):
        h = _hay(r)
        return 2 * sum(w in h for w in his) + sum(w in h for w in ctxw)
    ranked = sorted(((score(r), r) for r in rows), key=lambda x: -x[0])
    top = [r for sc, r in ranked if sc >= 2][:k]
    if not top:
        return None
    return " · ".join(f"id {r['id']}: {cut_item(ctx, r['description'] or r['text'] or '')}" + (f" (joke: {cut_item(ctx, r['joke'])})" if r["joke"] else "")
                      for r in top)


def recent_mine(ctx, hours: float = 3, limit: int = 8) -> list[str]:
    """Последние пузыри персоны в этом чате (за несколько часов) — чтобы не говорила одно и то же ход за ходом."""
    rows = ctx.db.recent_messages(ctx.chat_id, 30, since=time.time() - hours * 3600)
    return [" ".join((r["text"] or "").split())[:80] for r in rows if r["direction"] == "out" and (r["text"] or "").strip()][-limit:]


ASKS = re.compile(r"\?\s*$|^(а |и |ну |кстати |слушай )?(что|чо|чё|как|где|когда|почему|зачем|кто|сколько|какой|какая|"
                  r"какие|долго|скоро|ещё|еще|уже|ты|они|он|она)\b.*\b(ли|ещё|еще|уже|или)\b", re.I)


def her_questions(ctx, hours: float = 4, limit: int = 6) -> list[str]:
    """Вопросы персоны в этом чате за несколько часов — и что ответил собеседник. Без этого персона переспрашивает
    одно и то же («друзья ещё у тебя?» три раза за час): «что недавно написала» держит только последние пузыри."""
    rows = [r for r in ctx.db.recent_messages(ctx.chat_id, 80, since=time.time() - hours * 3600)
            if (r["text"] or "").strip() and not (r["text"] or "").startswith("[")]
    out = []
    for i, r in enumerate(rows):
        t = " ".join(r["text"].split())
        if r["direction"] != "out" or not ASKS.search(t):
            continue
        ans = []
        for x in rows[i + 1:]:
            if x["direction"] == "in":
                ans.append(" ".join(x["text"].split())[:60])
            elif ans:
                break
        out.append(f"«{t[:70]}» → they: " + (" / ".join(ans[:2]) and "«" + " / ".join(ans[:2]) + "»" or "no answer yet"))
    return out[-limit:]
