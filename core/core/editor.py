"""Редактор реплики перед отправкой: модель любит «красивости», которых живые люди не пишут.

Срабатывает только по признакам (дёшево): книжные образы и сценки («словно», «как в сказке», style.editor.imageryWords; разговорные «будто» / «звучит как» — нет),
действия в звёздочках (*лежу тихонько*) и ремарки в скобках («(смеётся)»), а на рофл собеседника — слишком длинный ответ. Короткий вызов модели переписывает
просто, в манере персоны (примеры — из примеры.md персоны); при ошибке уходит как было. Конфиг style.editor: {"enabled": true, "joke": true, "jokeMaxChars": 45}.
"""
from __future__ import annotations

import re

from app.llm.base import ChatRequest, LLMError
from app.skills import hook
from core.core.examples import examples, quoted

# только книжные образы: «будто», «как будто», «звучит как», «как робот» — обычная речь и часто основа шутки, их не ловим
IMAGERY = re.compile(r"\b(словно|точно как|с поклоном|из-за забора)\b|\b(как в фильме|как в сказке|винтик|гаечн)", re.I)


def imagery_rx(ctx):
    """Общие признаки + собственные словечки-образы персоны из конфига (style.editor.imageryWords)."""
    extra = (ctx.cfg.get("style", {}) or {}).get("editor", {}).get("imageryWords") or []
    return re.compile(IMAGERY.pattern + ("|" + "|".join(map(re.escape, extra)) if extra else ""), re.I)
ACTION = re.compile(r"(?m)^\s*\*[^*\n]{2,}\*\s*$|\*[а-яёa-z][^*\n]{2,}\*"
                    # ремарка в скобках строкой: «(прикусывает губу)», «(тихо вздыхает и убирает телефон)», «(пауза)»
                    r"|^\s*\((?=[^()\n]*\b(?:[а-яё]+(?:ает|яет|ует|ёт|ет|ит|ется|ится|ался|алась|ал|ала)|пауза|"
                    r"шёпот\w*|шепот\w*|вздох|тихо|молча)\b)[^()\n]{3,}\)\s*$")
JOKE = re.compile(r"ахах|хаха|хах|пхах|лол|кек|ору|ржу|😂|🤣|😭|💀|\)\)|xd|хд|рофл|шучу|\bага\b щас|"
                  r"\blol\b|lmao|lmfao|haha|hehe|\bjk\b|\bbruh\b|i'?m dead", re.I)
SKIP = re.compile(r"```|https?://|^\s*([-•*]|\d+[.)])\s", re.M)

PROMPT = """You edit a persona's line in Telegram so that it sounds like a living person, not a writer.
Rules:
- remove bookish invented images and little scenes, say the same thing directly and simply.{imagery}
  conversational comparisons and joke comparisons are living speech, keep them as they are;
{actions}
- do not explain the joke;{joke}
- keep the language of the line (do not translate) and everything else: meaning, lowercase letters, missing periods,
  swearing, emojis, [[reply_to:N]] marks, empty lines between messages;
- add nothing new. Nothing to fix — return the text as is.
Return only the final text."""
JOKE_RULE = ("\n- the other person is joking/teasing now — it is banter: keep ONE short comeback of 1–6 words, the way the "
             "persona answers teasing{jokes}, no question, no explanations and no offence; remove stock questions like "
             "\"where do you find this\"")
RETELL_PROMPT = """The persona was sent a picture/meme/video, and the sender HAS seen it. Below is the persona's draft
reply — in it the persona retells what is there. Living people do not do that. Throw the retelling out COMPLETELY and
return instead one short living reaction of 1–6 words matching the emotion of the draft, in the persona's style, in the
language of the draft{memes}. Keep the [[reply_to:N]] mark at the start if there was one. Return only the reaction."""



ACTIONS_CUT = ("- remove actions in asterisks (*lying quietly*) and stage directions in brackets like in a play "
               "(\"(pause)\")\n  completely; if there is nothing else — return exactly NO_REPLY;")
ACTIONS_RP = ("- a role-play is going on now: actions in asterisks are part of the game, keep them as they are; remove "
              "stage directions in brackets like in a play (\"(pause)\");")


def roleplay(ctx) -> bool:
    """Идёт ролевая по карточке сцены — тогда действия в звёздочках это ход персоны в игре, а не ремарка писателя."""
    try:
        from core.chat import scene
        return scene.card(ctx).get("mode") == "ролевая"
    except Exception:
        return False


def _eg(items: str, fmt: str) -> str:
    """Образцы персоны в подсказку — если они есть в её примеры.md; нет — фраза пропадает целиком."""
    return fmt.format(items) if items else ""


VISUAL = ("photo", "video", "animation", "video_note", "document")
EXPLAIN = re.compile(r"объясн|что там|чё там|че там|что на (нём|нем|ней|меме|фото|видео)|кто это|кто там|что это|о чём|о чем|понял[аи]?\??$", re.I)


def _stems(t: str) -> set[str]:
    return {w[:5] for w in re.findall(r"[а-яёa-z]{5,}", (t or "").lower())}


def shown(ctx) -> str:
    """Описания картинок/видео, которые персоне только что прислали."""
    return " ".join(md.meta.get("description", "") for m in ctx.batch for md in m.media if md.kind in VISUAL)


def retells(ctx, text: str) -> bool:
    """Персона пересказывает то, что ей прислали (а собеседник это сам видел)."""
    d = shown(ctx)
    if not d or EXPLAIN.search(ctx.text or ""):
        return False
    return len(_stems(text) & _stems(d)) >= 3


def his_joke(ctx) -> bool:
    t = (ctx.text or "").strip()
    if "?" in t:            # собеседник и спросил — ответ персоны на вопрос не «рофл», резать нельзя
        return False
    return bool(t) and not ctx.service and bool(JOKE.search(t))


@hook("outgoing", order=40)
async def editor(ctx, text: str) -> str:
    cfg = (ctx.cfg.get("style", {}) or {}).get("editor") or {}
    if not cfg.get("enabled") or SKIP.search(text) or (ctx.report.get("v2") and not cfg.get("v2")):   # v2: мысль вместо правки
        return text
    plain = re.sub(r"\[\[reply_to:\d+\]\]", "", text)
    joke = cfg.get("joke", True) and his_joke(ctx) and len(plain.strip()) > cfg.get("jokeMaxChars", 45)
    retell = retells(ctx, plain)
    joke = joke or retell
    rp = roleplay(ctx)
    why = [w for w, hit in (("образы", imagery_rx(ctx).search(plain)), ("звёздочки", not rp and ACTION.search(plain)),
                            ("пересказ картинки", retell), ("рофл длинно", joke and not retell)) if hit]
    if not why:
        return text
    try:
        rule = JOKE_RULE.format(jokes=_eg(quoted(ctx, "подкол"), " ({})")) if joke and not retell else ""
        system = (RETELL_PROMPT.format(memes=_eg(quoted(ctx, "мем"), ", the way the persona reacts to memes: {}")) if retell
                  else PROMPT.format(joke=rule, actions=ACTIONS_RP if rp else ACTIONS_CUT,
                                     imagery=_eg("; ".join(examples(ctx, "образы", 6)), " Examples: {};")))
        r = await ctx.engine.llm.chat(ChatRequest(system=system, max_tokens=2500,
                                                  messages=[{"role": "user", "content": ("The other person wrote: " + f"{ctx.text[-300:]}\n\n" if ctx.text else "")
                                                             + f"The line:\n{text}"}]), role="service")
    except LLMError:
        return text if rp else ACTION.sub("", text).strip() or text
    out = (r.text or "").strip()
    if not out:
        return text if rp else ACTION.sub("", text).strip() or text
    if joke and not out.upper().startswith("NO_REPLY"):   # на рофл — коротко, даже если модель оставила пачку
        keep, n = [], 0
        for b in [x.strip() for x in re.split(r"\n\s*\n", out) if x.strip()]:
            if keep and n + len(b) > cfg.get("jokeMaxChars", 45):
                break
            keep.append(b)
            n += len(b)
        out = "\n\n".join(keep)
    ctx.db.event("edited", why=why, before=text[:300], after=out[:300])
    ctx.report["edited"] = ", ".join(why)
    return out
