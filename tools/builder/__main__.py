"""Сборщик персоны (YPE-G). Пока — шаг 1: статистика письма из экспорта Telegram.

  python -m tools.builder who   <экспорт> [<экспорт> …]               — кто есть в переписке
  python -m tools.builder stats <экспорт> … --who "<имя>" [--out папка] — отчёт: stats.md + stats.json
  python -m tools.builder compare <папка/stats.json> [--db <paths.db>] [--chat id] [--hours 24] — похож ли бот на человека
  python -m tools.builder build <экспорт> … --who "<имя>[,<другое имя>]" [--owner "<имя собеседника>"] [--out папка]
                                                                     — черновик персоны целиком (модель; с --owner — и USER.md)
  python -m tools.builder check <папка персоны> — всё ли на месте в персоне
  python -m tools.builder replay <экспорт> --who "<имя>" [--n 25] [--judge провайдер:модель] — похож ли бот (судья 1–5)
  python -m tools.builder prompt "<сообщение собеседника>" [--turn v1|v2] — что получит модель (инструмент владельца)
  python -m tools.builder ab [--his 200] [--budget 3] — ход v1 против v2, слепой судья (инструмент владельца)
  python -m tools.builder manner <папка персоны> — цифры style.chat → раздел «Как выглядят мои сообщения» в её STYLE

--config — settings.json (по умолчанию YPEG_SETTINGS или ./settings.json), --persona — id персоны.

Экспорт — папка Telegram Desktop (HTML или JSON) или result.json. Несколько экспортов склеиваются (повторы по id убираются).
"""
from __future__ import annotations

import argparse
import importlib.util
import json
from pathlib import Path

from tools.builder.parse import load, speakers
from tools.builder.stats import analyze, config_hints


def merged(paths, alias: dict | None = None):
    """Несколько экспортов: повторы (одна переписка в двух выгрузках) убираются; разные чаты идут друг за другом,
    не перемешиваясь по времени. alias — разные имена одного человека в разных чатах → одно."""
    seen, out = set(), []
    for p in paths:
        part = []
        for m in sorted(load(p), key=lambda m: m.ts):
            if alias and m.sender in alias:
                m.sender = alias[m.sender]
            key = (round(m.ts), m.sender, m.text[:50], m.kind)
            if key not in seen:
                seen.add(key)
                part.append(m)
        out += part
    return out


def report(s: dict, hints: dict) -> str:
    t = s["text"]
    L = [f"# Как пишет {s['who']}", "",
         f"{s['messages']} сообщений ({s['share_of_chat_%']}% переписки) за {s['span_days']} дн., ответ обычно через "
         f"{s['response_sec_median']} с.", "", "## Текст", "| признак | значение |", "|---|---|"]
    names = {"words_median": "слов в сообщении (медиана)", "words_p90": "слов (90% сообщений не длиннее)",
             "one_word_%": "из одного слова, %", "over_15_words_%": "длиннее 15 слов, %",
             "msgs_per_burst_avg": "сообщений в пачке (в среднем)", "bursts_3plus_%": "пачек из 3+ сообщений, %",
             "with_comma_%": "с запятой, %", "end_dot_%": "с точкой в конце, %", "ellipsis_%": "с многоточием, %",
             "question_%": "с вопросом, %", "exclaim_%": "с «!», %", "starts_lowercase_%": "с маленькой буквы, %",
             "all_caps_%": "капсом целиком, %", "mat_%": "с матом, %", "emoji_%": "с эмодзи, %", "laugh_%": "со смехом, %",
             "reply_quote_%": "ответом-цитатой, %"}
    L += [f"| {names.get(k, k)} | {v} |" for k, v in t.items()]
    L += ["", "## Медиа, % сообщений человека", ", ".join(f"{k} {v}" for k, v in s["media_%"].items()) or "—",
          f"Пересланных: {s['forwarded']}", ""]
    for key, title in (("laughs", "Как смеётся"), ("emoji_top", "Эмодзи"), ("words_distinct", "Словечки человека (чаще, чем у собеседника)"),
                       ("openers", "Как начинает разговор (после 3 ч тишины)"), ("closers", "Последнее перед долгой паузой (прощания)"),
                       ("caps_examples", "Капсом")):
        L += [f"## {title}", ", ".join(s[key]) or "—", ""]
    L += ["## Черновик для persona.json", "```json", json.dumps(hints, ensure_ascii=False, indent=2), "```"]
    return "\n".join(L) + "\n"


COMMANDS = ["who", "stats", "compare", "check", "build", "replay", "sim", "human", "prompt", "ab", "models", "manner",
            "replicas", "export"]
OWN_MODULE = {"prompt", "ab", "models", "replicas", "export"}   # the owner's tools: absent from the public tree


def commands() -> list[str]:
    """Commands whose module is present, so the public tree does not offer ones that would crash on import."""
    return [c for c in COMMANDS if c not in OWN_MODULE or importlib.util.find_spec(f"tools.builder.{c}")]


def main():
    ap = argparse.ArgumentParser(prog="tools.builder")
    ap.add_argument("cmd", choices=commands())
    ap.add_argument("exports", nargs="*")
    ap.add_argument("--db", default=None, help="база бота (по умолчанию paths.db из конфига)")
    ap.add_argument("--chat", type=int)
    ap.add_argument("--hours", type=float, default=24)
    ap.add_argument("--config", default=None, help="settings.json (по умолчанию YPEG_SETTINGS или ./settings.json)")
    ap.add_argument("--persona", default=None, help="id персоны (по умолчанию PERSONA / settings.persona)")
    ap.add_argument("--chunks", type=int, default=120)
    ap.add_argument("--who")
    ap.add_argument("--owner", help="кто в переписке — будущий собеседник персонажа (для USER.md)")
    ap.add_argument("--out", default="build")
    ap.add_argument("--n", type=int, default=25, help="replay: сколько моментов")
    ap.add_argument("--ctx", type=int, default=40, help="replay: сколько сообщений до момента дать как историю")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--no-judge", action="store_true")
    ap.add_argument("--judge", default="", help="replay: модель судьи (провайдер:модель); по умолчанию models.service")
    ap.add_argument("--scenarios", type=int, default=10, help="sim: сколько сценариев (по --n его сообщений)")
    ap.add_argument("--his", type=int, default=200, help="ab: сколько его сообщений взять")
    ap.add_argument("--flirt", action="store_true", help="models: только моменты из флирта/горячих сцен")
    ap.add_argument("--models", default="", help="models: модели через запятую (провайдер:модель)")
    ap.add_argument("--turn", default="v1", choices=["v1", "v2"], help="prompt: какой ход показать")
    ap.add_argument("--topic", default="", help="replicas: только эта тема реплики.md")
    ap.add_argument("--scrub", default="", help="export: json замен (реальные имена) — хранить вне git")
    ap.add_argument("--set", action="append", default=[], help="export: поле persona.json, напр. id=mai или language=ru")
    ap.add_argument("--dry", action="store_true", help="export: только показать, ничего не писать")
    ap.add_argument("--budget", type=float, default=0, help="replay: остановиться, когда потрачено столько $")
    a = ap.parse_args()
    if a.cmd == "export":
        from .export import export
        rules = json.loads(Path(a.scrub).read_text(encoding="utf-8")) if a.scrub else {}
        patch = dict(kv.split("=", 1) for kv in a.set)
        r = export(Path(a.exports[0]), Path(a.out), rules, dry=a.dry, patch=patch)
        print(f"файлов: {len(r['files'])} · убрано: {r['scrubbed'] or '—'}")
        print("проверь глазами (слова с большой буквы посреди фразы):", ", ".join(r["check"]) or "—")
        return
    if a.cmd == "check":
        from tools.builder.check import check
        problems = check(a.exports[0])
        print("\n".join(problems) if problems else "✅ Всё на месте.")
        return
    if a.cmd == "compare":
        from tools.builder.compare import run
        p = Path(a.exports[0])
        real = json.loads((p / "stats.json" if p.is_dir() else p).read_text(encoding="utf-8"))["stats"]
        from app.config import Config
        cfg = Config.load(a.config, persona=a.persona, need_persona=False)   # нужны только модели и ключи if not (a.chat and a.db) else None
        chat = a.chat or cfg.owner_id
        print(run(real, a.db or cfg.get("paths.db"), int(chat), a.hours))
        return
    if a.cmd == "sim":
        import asyncio
        from app.config import Config
        from tools.builder.sim import report, run
        cfg = Config.load(a.config, persona=a.persona)
        res = asyncio.run(run(cfg, n=a.n if a.n != 25 else 20, scenarios=a.scenarios, judge_model=a.judge, seed=a.seed))
        out = Path(a.out)
        out.mkdir(parents=True, exist_ok=True)
        (out / "sim.md").write_text(report(res), encoding="utf-8")
        (out / "sim.json").write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"{res['name']}: {res['avg']} · ${sum(res['cost'].values()):.3f} → {out / 'sim.md'}")
        return
    if a.cmd == "manner":
        from tools.builder.manner import apply
        changed = apply(Path(a.exports[0]))
        print("\n".join(f"✏️ {c}" for c in changed) or "без изменений")
        return
    if a.cmd == "prompt":
        import asyncio
        from app.config import Config
        from tools.builder.prompt import dump, report
        res = asyncio.run(dump(Config.load(a.config, persona=a.persona), " ".join(a.exports), a.turn))
        out = Path(a.out)
        out.mkdir(parents=True, exist_ok=True)
        (out / f"prompt-{a.turn}.md").write_text(report(res), encoding="utf-8")
        print(f"→ {out / f'prompt-{a.turn}.md'}")
        return
    if a.cmd == "replicas":
        import asyncio
        from app.config import Config
        from tools.builder.replicas import report, run
        res = asyncio.run(run(lambda: Config.load(a.config, persona=a.persona), n=a.n if a.n != 25 else 20,
                              topic=a.topic, ctx_n=a.ctx if a.ctx != 40 else 6, judge_model=a.judge, seed=a.seed))
        out = Path(a.out)
        out.mkdir(parents=True, exist_ok=True)
        (out / "replicas.md").write_text(report(res), encoding="utf-8")
        (out / "replicas.json").write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"живым сочли {res['fooled']}/{res['n']} · тот же человек {res['same']['avg']}/5 · манера "
              f"{round(res['manner']['match_avg'] * 100)}% · ${res['cost']} → {out / 'replicas.md'}")
        return
    if a.cmd == "models":
        import asyncio
        from app.config import Config
        from tools.builder.models import blind, report, run
        out = Path(a.out)
        out.mkdir(parents=True, exist_ok=True)
        (out / "models.jsonl").unlink(missing_ok=True)
        res = asyncio.run(run(lambda: Config.load(a.config, persona=a.persona), a.models.split(","), a.n, a.ctx,
                              a.judge, a.budget or 8.0, a.seed, partial=str(out / "models.jsonl"), flirt=a.flirt))
        (out / "models.md").write_text(report(res), encoding="utf-8")
        (out / "models.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
        sheet, keys = blind(res)
        (out / "blind.md").write_text(sheet, encoding="utf-8")
        (out / "key.json").write_text(json.dumps(keys, ensure_ascii=False, indent=1), encoding="utf-8")
        print(" · ".join(f"{m.split('/')[-1]}: место {s['place']}, 1-х {s['first']}" for m, s in res["models"].items())
              + f" · ${res['spent']} → {out / 'models.md'}")
        return
    if a.cmd == "ab":
        import asyncio
        from app.config import Config
        from tools.builder.ab import report, run
        out = Path(a.out)
        out.mkdir(parents=True, exist_ok=True)
        (out / "ab.jsonl").unlink(missing_ok=True)
        res = asyncio.run(run(lambda: Config.load(a.config, persona=a.persona), a.his, a.ctx, a.judge,
                              a.budget or 3.0, a.seed, partial=str(out / "ab.jsonl")))
        (out / "ab.md").write_text(report(res), encoding="utf-8")
        (out / "ab.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"v2 {res['wins']['v2']} : v1 {res['wins']['v1']} (= {res['wins']['=']}) · ${res['cost']} → {out / 'ab.md'}")
        return
    if a.cmd == "human":
        import asyncio
        from app.config import Config
        from tools.builder.human import report, run
        cfg = Config.load(a.config, persona=a.persona)
        if a.db:
            cfg.data.setdefault("paths", {})["db"] = a.db
        res = asyncio.run(run(cfg, hours=a.hours, judge_model=a.judge))
        out = Path(a.out)
        out.mkdir(parents=True, exist_ok=True)
        (out / "human.md").write_text(report(res), encoding="utf-8")
        (out / "human.json").write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"{res['name']}: {res['avg']} · ${res['cost']:.3f} → {out / 'human.md'}")
        return
    names = [x.strip() for x in (a.who or "").split(",") if x.strip()]
    msgs = merged(a.exports, {n: names[0] for n in names} if names else None)
    a.who = names[0] if names else None
    if a.cmd == "replay" and a.who:
        import asyncio
        from app.config import Config
        from tools.builder.replay import report, run
        cfg = Config.load(a.config, persona=a.persona)
        res = asyncio.run(run(cfg, msgs, a.who, a.n, a.ctx, a.seed, judge=not a.no_judge, budget=a.budget,
                             judge_model=a.judge))
        out = Path(a.out)
        out.mkdir(parents=True, exist_ok=True)
        (out / "replay.md").write_text(report(res), encoding="utf-8")
        (out / "replay.json").write_text(json.dumps({k: v for k, v in res.items() if k != "rows"}, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"{res['model']}: судья ({res['judge_model']}) {res['judge']}/5 · письмо {res['style']}% · моментов {res['n']} · ${sum(res['cost'].values()):.3f} → {out / 'replay.md'}")
        return
    if a.cmd == "build" and a.who:
        import asyncio
        from app.config import Config
        from app.llm.router import LLM
        from tools.builder.build import Builder, write_persona
        cfg = Config.load(a.config, persona=a.persona, need_persona=False)   # нужны только модели и ключи
        llm = LLM(cfg.get("providers"), cfg.get("models"))
        out = Path(a.out)
        b = Builder(llm, out)
        res = asyncio.run(b.run(msgs, a.who, a.chunks, owner=a.owner))
        res["her_texts"] = [m.text for m in msgs if m.sender == a.who and m.text]
        p = write_persona(res, out)
        (out / "stats.json").write_text(json.dumps({"stats": res["stats"], "config": config_hints(res["stats"])}, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"готово: {p} · кусков {res['chunks']}, фактов-сырых {res['raw_facts']}, вызовов модели {b.calls}, токенов ~{b.tokens}")
        print("для других людей заведите guest/ (сборщик её не создаёт) — как: docs/setup.md, раздел guest/")
        return
    if a.cmd == "who" or not a.who:
        for name, n in speakers(msgs):
            print(f"{n:6}  {name}")
        return
    s = analyze(msgs, a.who)
    h = config_hints(s)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "stats.json").write_text(json.dumps({"stats": s, "config": h}, ensure_ascii=False, indent=2), encoding="utf-8")
    (out / "stats.md").write_text(report(s, h), encoding="utf-8")
    print(report(s, h))


if __name__ == "__main__":
    try:
        main()
    except ModuleNotFoundError as e:   # личные инструменты владельца подключаются только в его запуске
        if not (e.name or "").startswith("tools."):
            raise
        raise SystemExit(f"этой команды нет в этой сборке ({e.name})")
