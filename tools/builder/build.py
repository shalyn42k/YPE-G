"""Сборщик, шаг 2 — с моделью: из переписки — факты, примеры по ситуациям, черновики SOUL/STYLE/IDENTITY/примеры.

Схема (дёшево, одна модель роли service из конфига — любая: OpenRouter, Gemini, локальная):
  map    — переписка режется на куски по ~400 сообщений; на каждый кусок модель выписывает факты о человеке
           и его ответы в типовых ситуациях (дословно, с тем, на что он отвечал);
  reduce — факты по темам сливаются в факты/<тема>.md с keys и пометкой уверенности; из примеров
           выбираются лучшие на ситуацию; по статистике + примерам + фактам пишутся STYLE.md, SOUL.md, IDENTITY.md.
Каждый шаг сохраняется в <out>/cache — повторный запуск не платит за уже сделанное.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

from app.llm.base import ChatRequest
from tools.builder.parse import Msg
from tools.builder.stats import MAT, analyze, config_hints

TOPICS = ["о_себе", "учёба_работа", "люди", "еда", "игры_аниме_кино", "музыка", "внешность_стиль", "распорядок_привычки",
          "мнения_вкусы", "мечты_планы", "отношения_с_людьми", "юмор_мемы", "другое"]
SITUATIONS = ["привет", "прощание", "ржака", "подкол", "мем", "злость", "усталость", "грусть", "радость", "интерес",
              "забота", "отказ", "спор", "смущение", "скука", "просьба"]

MAP = """Ниже кусок переписки из Telegram ({when}). ПЕРСОНА — человек, по которому мы собираем персонажа; остальные подписаны своими именами.
Выпиши из этого куска:
1) facts — факты о ПЕРСОНЕ (не о собеседниках): чем занимается, что любит/не любит, привычки, люди вокруг (имя + кто),
   мнения, планы, вкусы, как относится к каждому собеседнику (по имени!). Коротко, своими словами, от третьего лица.
   when — месяц и год из шапки куска (факты меняются: возраст, класс, работа).
   topic — одна из: {topics}. quote — слова ПЕРСОНЫ, на которых факт основан (до 80 символов).
   НЕ записывай: интимное/сексуальное, адреса, телефоны, документы, пароли, номера карт; национальность, религию, здоровье,
   семейные конфликты, влюблённости — это личное, а не характер персонажа; чужие тайны и здоровье других.
2) examples — ответы ПЕРСОНЫ в типовых ситуациях, ДОСЛОВНО как в переписке (несколько подряд — через « / »):
   situation — одна из: {situations}; context — на что это ответ (коротко, до 80 символов); reply — слова ПЕРСОНЫ.
   Бери самые характерные, 0–2 на ситуацию, только где ситуация явная.{owner_part}
Не больше 20 фактов и 15 примеров. Без пояснений, только JSON.
Верни СТРОГО JSON: {{"facts": [{{"topic": "...", "text": "...", "quote": "...", "when": "2025-12"}}], "examples": [{{"situation": "...", "context": "...", "reply": "..."}}]{owner_json}}}"""

MAP_OWNER = """
3) about_owner — что ПЕРСОНА знает о собеседнике «{owner}» (это будущий собеседник персонажа): кто это для ПЕРСОНЫ,
   учёба и работа, что любит, общие шутки, прозвища, договорённости, как ПЕРСОНА обращается к «{owner}». Те же запреты, что в п.1. До 10 пунктов."""

FACTS = """Ниже факты об одном человеке (ПЕРСОНА) по теме «{topic}», выписанные из разных кусков переписки (в скобках — слова ПЕРСОНЫ).
Слей в один файл фактов персонажа: убери повторы, объедини одно и то же, противоречия — отметь. Коротко, пунктами «- …», от третьего лица.
Встречалось много раз — пиши уверенно; один раз и туманно — допиши «(один раз — подробностей не выдумывать)».
У фактов есть дата [ГГГГ-ММ]: что меняется со временем (возраст, класс, работа, с кем общается) — бери САМОЕ СВЕЖЕЕ, старое не пиши.
Про людей — по именам, не «собеседник». Ничего не добавляй от себя. СТРОГО не больше 25 пунктов, каждый до 200 символов.
keys — 10–40 слов и основ слов (в нижнем регистре, части слов ок: «майн», «аниме», «шахмат»), по которым в разговоре понятно, что речь об этой теме.
Верни СТРОГО JSON: {{"keys": ["..."], "body": "- ...\\n- ..."}}"""

PICK = """Ниже реальные ответы ПЕРСОНЫ в ситуации «{sit}» (context — на что это ответ). Выбери до 8 самых характерных и разных —
те, по которым лучше всего слышно манеру. Не меняй ни буквы в reply.
Верни СТРОГО JSON: {{"picked": [{{"context": "...", "reply": "..."}}]}}"""

STYLE = """Напиши STYLE.md для персонажа, который должен писать в Telegram ТОЧНО как человек из переписки. Обращайся к персонажу на «ты»;
род в глаголах — тот, в котором человек пишет о себе в своих ответах.
Даны: статистика письма (посчитана по переписке) и реальные ответы по ситуациям.
Структура (markdown):
- вступление: это твои реальные сообщения, копируй манеру (длину, ритм, пачки, пунктуацию), а не слова;
- **Главное** — 4–6 строк: длина, пачки, запятые/точки/капс/мат/смех/эмодзи — с числами из статистики, простыми словами («примерно каждое 10-е»);
- **Как ты смеёшься**, **Твои словечки**, **Эмодзи** — из статистики;
- **По ситуациям** — подзаголовок на ситуацию и 3–6 реплик дословно (контекст → реплика);
- **Чего ты НЕ пишешь** — 6–10 пунктов: ассистентские фразы, длинные предложения, выдуманные метафоры, вопрос в каждом сообщении,
  пересказ присланного, что не совпадает со статистикой (например точки в конце, если их нет).
Только markdown, без вступлений от себя."""

SOUL = """Напиши SOUL.md — портрет человека из переписки для персонажа, который будет говорить от первого лица этого
человека (обращайся на «ты»; род в глаголах — тот, в котором человек пишет о себе в ответах). Даны факты по темам и
ответы по ситуациям. Коротко (40–70 строк): кто ты (возраст/учёба/работа/город — только если есть в фактах),
характер (5–8 черт с примерами, как это проявляется в переписке), что любишь и что бесит, как ты общаешься с людьми,
как относишься к людям вокруг (по именам). Владельца бота тут не описывай — это отдельный файл USER.md.
Не выдумывай ничего, чего нет в фактах; неизвестное просто опусти. Национальность, религию, здоровье, семейные конфликты не пиши.
Затем строкой «===» и IDENTITY.md: 3–4 строки — имя (если неизвестно — «Имя: (заполни)»), ник, 4–6 черт через запятую.
Затем «===» и одна строка vibe (характер для служебных решений, до 140 символов)."""

USER = """Напиши USER.md — что персонаж (обращайся к нему на «ты») знает о «{owner}»: это человек, с которым персонаж будет
переписываться. Даны пункты из разных кусков переписки. Коротко (15–35 строк, markdown): кто это тебе и как давно вы общаетесь,
как ты обращаешься к «{owner}», учёба и работа, что любит, ваши общие шутки и договорённости, что тебя в этом человеке бесит/радует.
Свежее важнее старого. Ничего не выдумывай. Интимное, адреса, здоровье, документы — не пиши."""


REACT = """Напиши реакции.md — как человек из переписки обычно реагирует. Даны реальные ответы по ситуациям.
Для каждой ситуации — раздел «## <ситуация>» и 1–3 короткие строки: что человек обычно делает (подыгрывает, отшучивается,
коротко, переводит тему, злится…) — по ответам, не выдумывая. Без готовых фраз и без приказов: это описание
привычки, слова возьмутся из настоящих реплик. Разделы, где ответов мало, — пропусти.
Только markdown, без вступлений."""

PRESET = ["life", "stickers", "memes", "gallery", "proactive", "learning", "relationship"]   # компаньон + отношения


def _json(text: str) -> dict:
    m = re.search(r"\{.*\}", text or "", re.S)
    try:
        return json.loads(m.group(0)) if m else {}
    except ValueError:
        pass
    # обрезанный ответ (кончились токены) — спасаем все целые объекты внутри
    facts, exs, picked = [], [], []
    for x in re.finditer(r"\{[^{}]*\}", text or ""):
        try:
            o = json.loads(x.group(0))
        except ValueError:
            continue
        if "topic" in o:
            facts.append(o)
        elif "situation" in o:
            exs.append(o)
        elif "reply" in o:
            picked.append(o)
    out = {k: v for k, v in (("facts", facts), ("examples", exs), ("picked", picked)) if v}
    return out


def chunks(msgs: list[Msg], size: int = 400) -> list[str]:
    import datetime as dt
    rows = [(m.ts, f"{m.sender}: {' '.join((m.text or f'[{m.kind}]').split())[:220]}") for m in msgs
            if (m.text or m.kind != "text") and not m.forwarded]
    out = []
    for i in range(0, len(rows), size):
        part = rows[i:i + size]
        a, b = (dt.datetime.fromtimestamp(part[0][0]), dt.datetime.fromtimestamp(part[-1][0]))
        out.append(f"[переписка {a:%Y-%m} — {b:%Y-%m}]\n" + "\n".join(r for _, r in part))
    return out


class Builder:
    """owner — имя собеседника в переписке, о котором пишется USER.md.
    done/total — прогресс для меню (обновляется по ходу)."""

    def __init__(self, llm, out: Path, conc: int = 6, log=print):
        self.llm, self.out, self.sem, self.log = llm, out, asyncio.Semaphore(conc), log
        (out / "cache").mkdir(parents=True, exist_ok=True)
        self.calls = 0
        self.tokens = 0
        self.done = 0
        self.total = 0
        self.stage = ""

    async def ask(self, key: str, system: str, user: str, max_tokens: int = 12000, raw: bool = False):
        # в ключе кеша — отпечаток промпта и куска: поменялся промпт или переписка — шаг пересчитается, остальное из кеша
        key = f"{key}_{hashlib.sha1((system + '\0' + user).encode()).hexdigest()[:8]}"
        p = self.out / "cache" / f"{key}.json"
        try:
            if p.exists():
                d = json.loads(p.read_text(encoding="utf-8"))
                return d["text"] if raw else d["data"]
            async with self.sem:
                for _ in range(2):
                    try:
                        r = await self.llm.chat(ChatRequest(system=system, messages=[{"role": "user", "content": user}],
                                                            max_tokens=max_tokens, reasoning="none"), role="service")
                    except Exception as e:
                        self.log(f"  {key}: ошибка {e}, ещё раз")
                        await asyncio.sleep(3)
                        continue
                    self.calls += 1
                    u = getattr(r, "usage", None) or {}
                    self.tokens += int((u.get("total_tokens") if isinstance(u, dict) else 0) or 0)
                    data = _json(r.text)
                    if raw or data:
                        p.write_text(json.dumps({"text": r.text, "data": data}, ensure_ascii=False), encoding="utf-8")
                        return r.text if raw else data
                    (self.out / "cache" / f"_fail_{key}.txt").write_text(f"{r.text}\n\n{getattr(r, 'usage', '')}", encoding="utf-8")
                    self.log(f"  {key}: не JSON (сохранила в _fail_{key}.txt), ещё раз")
            return "" if raw else {}
        finally:
            self.done += 1

    @staticmethod
    def plan(msgs: list[Msg], max_chunks: int = 120) -> int:
        """Сколько кусков пойдёт в модель (для оценки до запуска)."""
        n = len(chunks(msgs))
        return min(n, max_chunks)

    async def run(self, msgs: list[Msg], who: str, max_chunks: int = 120, owner: str | None = None) -> dict:
        stats = analyze(msgs, who)
        label = "ПЕРСОНА"
        renamed = [Msg(m.id, m.ts, label if m.sender == who else m.sender, m.text, m.kind, m.reply_to, m.forwarded) for m in msgs]
        parts = chunks(renamed)
        if len(parts) > max_chunks:      # очень длинная переписка — равномерная выборка
            step = len(parts) / max_chunks
            parts = [parts[int(i * step)] for i in range(max_chunks)]
        self.total = len(parts) + len(TOPICS) + len(SITUATIONS) + 2 + (1 if owner else 0)   # оценка сверху
        self.stage = "читаю переписку"
        self.log(f"map: {len(parts)} кусков")
        sys_map = MAP.format(topics=", ".join(TOPICS), situations=", ".join(SITUATIONS), when="даты — в первой строке",
                             owner_part=MAP_OWNER.format(owner=owner) if owner else "",
                             owner_json=', "about_owner": ["..."]' if owner else "")
        maps = await asyncio.gather(*(self.ask(f"map_{i:03}", sys_map, p) for i, p in enumerate(parts)))
        facts, exs, about = defaultdict(list), defaultdict(list), []
        for d in maps:
            for f in d.get("facts") or []:
                if isinstance(f, dict) and f.get("text"):
                    facts[f.get("topic") if f.get("topic") in TOPICS else "другое"].append(
                        f"[{f.get('when', '?')}] {f['text']} ({f.get('quote', '')})")
            for e in d.get("examples") or []:
                if isinstance(e, dict) and e.get("reply") and e.get("situation") in SITUATIONS:
                    exs[e["situation"]].append({"context": e.get("context", ""), "reply": e["reply"]})
            about += [x for x in d.get("about_owner") or [] if isinstance(x, str) and x.strip()]
        self.log(f"reduce: фактов {sum(map(len, facts.values()))} по {len(facts)} темам, примеров {sum(map(len, exs.values()))}")
        topics = [t for t in TOPICS if facts.get(t)]
        sits = [s for s in SITUATIONS if exs.get(s)]
        self.total = len(parts) + len(topics) + len(sits) + 2 + (1 if owner and about else 0)
        self.stage = "свожу факты и примеры"
        merged = await asyncio.gather(*(self.ask(f"facts_{t}", FACTS.format(topic=t), "\n".join(f"- {x}" for x in facts[t][:300]))
                                        for t in topics))
        picked = await asyncio.gather(*(self.ask(f"pick_{s}", PICK.format(sit=s), json.dumps(exs[s][:80], ensure_ascii=False))
                                        for s in sits))
        examples = {s: (d.get("picked") or [])[:8] for s, d in zip(sits, picked)}
        ex_text = "\n".join(f"## {s}\n" + "\n".join(f"- {e.get('context', '')} → {e.get('reply', '')}" for e in v)
                            for s, v in examples.items() if v)
        st_text = json.dumps(stats, ensure_ascii=False, indent=1)
        fact_text = "\n\n".join(f"## {t}\n{d.get('body', '')}" for t, d in zip(topics, merged) if d.get("body"))
        self.stage = "пишу SOUL / STYLE / USER"
        jobs = [self.ask("react", REACT, ex_text, 4000, raw=True),
                self.ask("style", STYLE, f"=== Статистика ===\n{st_text}\n\n=== Ответы по ситуациям ===\n{ex_text}", 8000, raw=True),
                self.ask("soul", SOUL, f"=== Факты ===\n{fact_text}\n\n=== Ответы по ситуациям ===\n{ex_text}", 8000, raw=True)]
        if owner and about:
            jobs.append(self.ask("user", USER.format(owner=owner), "\n".join(f"- {x}" for x in about[:300]), 6000, raw=True))
        react, style, soul, *user = await asyncio.gather(*jobs)
        self.stage = "готово"
        return {"stats": stats, "facts": dict(zip(topics, merged)), "examples": examples, "style": style, "soul": soul,
                "reactions": react, "all_examples": {k: v[:200] for k, v in exs.items()},
                "user": user[0] if user else "", "owner": owner,
                "chunks": len(parts), "raw_facts": sum(map(len, facts.values()))}


def write_persona(res: dict, out: Path) -> Path:
    p = out / "persona"
    (p / "факты").mkdir(parents=True, exist_ok=True)
    soul, ident, vibe = ([x.strip() for x in re.split(r"^===\s*$", res["soul"], flags=re.M)] + ["", ""])[:3]
    (p / "SOUL.md").write_text(soul + "\n", encoding="utf-8")
    (p / "IDENTITY.md").write_text(ident + "\n", encoding="utf-8")
    (p / "STYLE.md").write_text(res["style"].strip() + "\n", encoding="utf-8")
    if (res.get("user") or "").strip():
        (p / "USER.md").write_text(res["user"].strip() + "\n", encoding="utf-8")
    for t, d in res["facts"].items():
        if d.get("body"):
            d["body"] = "\n".join([l for l in d["body"].splitlines() if l.strip()][:30])
            keys = ", ".join(k.strip().lower() for k in d.get("keys") or [] if isinstance(k, str) and k.strip())
            (p / "факты" / f"{t.replace('_', '-')}.md").write_text(f"---\nkeys: [{keys}]\n---\n{d['body'].strip()}\n", encoding="utf-8")
    ex = res["examples"]
    mat = Counter(m.group(0).lower() for t in res.get("her_texts", []) for m in MAT.finditer(t))
    sec = {"подкол": [e["reply"] for e in ex.get("подкол", [])], "мем": [e["reply"] for e in ex.get("ржака", []) + ex.get("мем", [])],
           "прощание": [e["reply"] for e in ex.get("прощание", [])], "мат": [w for w, _ in mat.most_common(8)]}
    lines = ["# Примеры — ответы в типовых ситуациях", "",
             "Собрано сборщиком из переписки. Образец манеры, не заготовки.", ""]
    for k, v in sec.items():
        if v:
            lines += [f"## {k}", *[f"- {x}" for x in v[:10]], ""]
    lines += ["## образы", "- «ты с гаечным ключом бегаешь» → «чё ты там чинишь»", ""]
    (p / "примеры.md").write_text("\n".join(lines), encoding="utf-8")
    meta = {"vibe": vibe}          # черновик persona.json: id/name/tz допишешь сам
    for dotted, val in config_hints(res["stats"]).items():
        node = meta
        *path, last = dotted.split(".")
        for k in path:
            node = node.setdefault(k, {})
        node[last] = val
    meta.setdefault("plugins", {})["recommended"] = PRESET
    (p / "persona.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    write_replicas(res.get("all_examples") or {}, p)
    if (res.get("reactions") or "").strip():
        (p / "реакции.md").write_text(res["reactions"].strip() + "\n", encoding="utf-8")
    from tools.builder.manner import apply
    apply(p, (meta.get("style") or {}).get("chat") or {})
    return p


def write_replicas(exs: dict, p: Path) -> None:
    """Все настоящие ответы человека из переписки — реплики.md (ход берёт отсюда образцы манеры)."""
    lines = ["# Реплики — как человек на самом деле пишет", "",
             "Настоящие ответы из переписки (сборщик). Формат: «- ты: … → я: …», пузыри через « / ».", ""]
    for sit, items in exs.items():
        rows = []
        for e in items:
            his = " ".join(str(e.get("context") or "").split())[:200]
            she = " / ".join(x.strip() for x in str(e.get("reply") or "").splitlines() if x.strip())[:300]
            if she and "→" not in his + she:
                rows.append(f"- ты: {his} → я: {she}" if his else f"- (начало) я: {she}")
        if rows:
            lines += [f"## {sit}", *rows, ""]
    if len(lines) > 4:
        (p / "реплики.md").write_text("\n".join(lines), encoding="utf-8")
