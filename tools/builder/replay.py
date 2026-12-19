"""Похожесть, шаг 2: прогнать бота по настоящей переписке и сравнить его ответы с настоящими ответами человека.

  python -m tools.builder replay <экспорт> --who "<имя>" [--persona <id>] [--n 25] [--ctx 40] [--seed 1] [--out build/replay]

Берёт N моментов, где собеседник написал, а человек ответил. Боту даётся всё, что было до этого (последние --ctx
сообщений как история разговора), и сообщения собеседника — как новый ход. Ответ бота сравнивается с настоящим:
  - письмо (длина, пачки, мат, вопросы… — как в compare);
  - модель-судья ставит 1–5: «насколько это похоже на то, что ответил бы человек» (стиль, смысл, отношение).
Ничего не пишет в настоящую базу и папку персоны: база, рабочая папка — временные; Telegram — консоль (никуда не уходит).
Стоит ~2 вызова модели на момент.
"""
from __future__ import annotations

import json
import random
import re
import shutil
import tempfile
import time
from pathlib import Path

from app.llm.base import ChatRequest, LLMError
from tools.builder.compare import compare
from tools.builder.parse import Msg
from tools.builder.stats import analyze

JUDGE = """Ты сравниваешь две реплики в переписке. Есть кусок переписки, затем НАСТОЯЩИЙ ответ человека ({who})
и ответ БОТА, который её изображает. Оцени, насколько ответ бота похож на то, что ответила бы она сама в этот момент:
манера письма (длина, пачки, мат, смех, регистр — не важно), отношение и эмоция, о чём она бы сказала, уместность.
Совпадение слов не нужно — нужно «да, это могла написать она».
Верни строго JSON: {{"score": 1..5, "why": "одна короткая фраза: в чём главное отличие"}}"""


def points(msgs: list[Msg], who: str, n: int, ctx_n: int, seed: int) -> list[tuple[int, int, int]]:
    """(начало пачки собеседника, начало ответа, конец ответа) — моменты «собеседник написал → человек ответил»."""
    out = []
    i = ctx_n
    while i < len(msgs) - 1:
        if msgs[i].sender != who and msgs[i + 1].sender == who:
            a = i
            while a > 0 and msgs[a - 1].sender != who and msgs[i].ts - msgs[a - 1].ts < 600:
                a -= 1
            b = i + 1
            while b + 1 < len(msgs) and msgs[b + 1].sender == who and msgs[b + 1].ts - msgs[b].ts < 300:
                b += 1
            if msgs[i + 1].ts - msgs[i].ts < 3600 and any(m.text for m in msgs[a:i + 1]):
                out.append((a, i + 1, b + 1))
            i = b + 1
        else:
            i += 1
    random.Random(seed).shuffle(out)
    return sorted(out[:n])


def _line(m: Msg) -> str:
    return m.text or f"[{m.kind}]"


def history(msgs: list[Msg], who: str) -> list[dict]:
    """Кусок переписки → история модели: сообщения собеседника — user, ответы человека — assistant (пачка — пузыри через
    пустую строку)."""
    out: list[dict] = []
    for m in msgs:
        role = "assistant" if m.sender == who else "user"
        if out and out[-1]["role"] == role:
            out[-1]["content"] += ("\n\n" if role == "assistant" else "\n") + _line(m)
        else:
            out.append({"role": role, "content": _line(m)})
    return out


async def run(cfg, msgs: list[Msg], who: str, n: int = 25, ctx_n: int = 40, seed: int = 1, judge: bool = True,
              log=print, budget: float = 0.0, judge_model: str = "") -> dict:
    from app.channels.base import Incoming
    from app.channels.console import ConsoleChannel
    from app import timeutil
    from app.main import build
    tmp = Path(tempfile.mkdtemp(prefix="ypeg-replay-"))
    real_db = cfg.get("paths.db")
    owner = int(cfg.owner_id or 1)
    d = cfg.data
    d.setdefault("paths", {}).update({"db": str(tmp / "replay.db"), "state": str(tmp / "state"), "gallery": str(tmp / "gallery"),
                                      "data": str(tmp)})
    d["paths"].pop("vault", None)
    models = d.setdefault("models", {})
    models["judge"] = judge_model or models.get("service") or models.get("chat")   # судья — своя модель или service
    d.setdefault("chat", {}).update({"debounceSec": 0, "humanDelay": False})
    d.setdefault("behavior", {}).setdefault("sleep", {})["enabled"] = False
    d.setdefault("debug", {})["thoughts"] = False   # прогон не шлёт карточки ходов в «мозг» владельца
    cfg.set = lambda *a, **k: None          # ничего не сохраняем в settings.json
    (tmp / "state").mkdir(parents=True, exist_ok=True)
    eng = build(cfg, ConsoleChannel(owner, out=open("/dev/null", "w")))
    _copy_media(real_db, eng.db)   # галерея и мемы персоны — чтобы могла ими отвечать (только чтение настоящей базы)
    results = []
    spent = {"bot": 0.0, "judge": 0.0}
    try:
        for k, (a, s, e) in enumerate(points(msgs, who, n, ctx_n, seed), 1):
            before = msgs[max(0, a - ctx_n):a]
            his = msgs[a:s]
            real = msgs[s:e]
            fresh_moment(eng.db, owner)
            sess = eng.db.new_session(owner)
            eng.db.append_history(owner, history(before, who), session=sess)
            t0 = time.time()
            timeutil.SHIFT = his[0].ts - t0     # персона видит час и день того момента, а не «сейчас»
            batch = [Incoming(chat_id=owner, sender_id=owner, text=m.text or "", msg_id=10_000_000 + a + j)
                     for j, m in enumerate(his) if m.text] or [Incoming(chat_id=owner, sender_id=owner, text="[стикер]")]
            try:
                await eng.reply(batch)
            except Exception as ex:   # один момент упал — идём дальше
                log(f"  {k}: ошибка хода: {ex}")
                continue
            bot = [r["text"] for r in eng.db.conn.execute(
                "SELECT text FROM messages WHERE chat_id=? AND direction='out' AND ts>=? ORDER BY ts, id", (owner, t0))]
            item = {"when": time.strftime("%Y-%m-%d %H:%M", time.localtime(his[0].ts)),
                    "context": [f"{'она' if m.sender == who else 'он'}: {_line(m)}" for m in before[-6:]],
                    "his": [_line(m) for m in his], "real": [_line(m) for m in real], "bot": bot}
            if judge:
                item.update(await _judge(eng, who, item))
                spent["judge"] += item.pop("cost", 0.0)
            results.append(item)
            spent["bot"] = sum(float(json.loads(r[0]).get("cost") or 0) for r in eng.db.conn.execute(
                "SELECT data FROM events WHERE kind='turn'"))
            log(f"  {k}/{n}: " + (f"{item.get('score', '?')}/5 " if judge else "") + f"${sum(spent.values()):.3f} "
                + " / ".join(bot)[:80])
            if budget and sum(spent.values()) >= budget:
                log(f"  стоп: потрачено ${sum(spent.values()):.3f} ≥ бюджета ${budget}")
                break
    finally:
        timeutil.SHIFT = 0.0
        eng.db.close()
        shutil.rmtree(tmp, ignore_errors=True)
    res = summarize(results, who)
    res["cost"] = {k: round(v, 4) for k, v in spent.items()}
    res["model"] = cfg.get("models.chat")
    res["judge_model"] = cfg.get("models.judge")
    return res


# что тянется из момента в момент и глушит следующие: «занята до…», сон, отложенное недосказанное
TRANSIENT = ("busy", "busy:inbound", "busy:lastUrgent", "sleep", "dayplan")


def fresh_moment(db, chat: int) -> None:
    """Каждый момент — отдельная сцена: сбросить состояния, которые живут часы реального времени."""
    for k in TRANSIENT:
        db.conn.execute("DELETE FROM state WHERE key=?", (k,))
    db.conn.execute("DELETE FROM state WHERE key LIKE ?", (f"unsaid:{chat}%",))


def _copy_media(src: str | None, db) -> None:
    import sqlite3
    if not src or not Path(src).is_file():
        return
    c = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
    c.row_factory = sqlite3.Row
    for key in ("gallery", "stickers"):              # фото и каталог стикеров персоны — иначе в песочнице стикер не отправить
        g = c.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
        if g:
            db.set(key, json.loads(g["value"]))
    rows = c.execute("SELECT * FROM pics WHERE status='ok'").fetchall()
    if rows:
        cols = rows[0].keys()
        db.conn.executemany(f"INSERT OR IGNORE INTO pics({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                            [tuple(r) for r in rows])
    c.close()


async def _judge(eng, who: str, it: dict) -> dict:
    body = ("Переписка до этого:\n" + "\n".join(it["context"]) + "\n\nОн пишет:\n" + "\n".join(it["his"]) +
            "\n\nНАСТОЯЩИЙ ответ:\n" + "\n".join(it["real"]) + "\n\nОтвет БОТА:\n" + ("\n".join(it["bot"]) or "(промолчал)"))
    try:
        r = await eng.llm.chat(ChatRequest(system=JUDGE.format(who=who), messages=[{"role": "user", "content": body}],
                                           max_tokens=400, reasoning="none"), role="judge")
        m = re.search(r"\{.*\}", r.text or "", re.S)
        j = json.loads(m.group(0)) if m else {}
        return {"score": int(j.get("score", 0)) or None, "why": str(j.get("why", ""))[:200],
                "cost": float((r.usage or {}).get("cost") or 0)}
    except (LLMError, ValueError) as ex:
        return {"score": None, "why": f"судья не ответил: {ex}"}


def summarize(results: list[dict], who: str) -> dict:
    def as_msgs(key: str, name: str) -> list[Msg]:
        out, t = [], 0.0
        for it in results:
            t += 3600
            for x in it["his"]:
                out.append(Msg(len(out), t, "him", x))
            for j, x in enumerate(it[key]):
                kind = "sticker" if x.startswith("[стикер") else "photo" if x.startswith(("[фото", "[мем", "[картин")) else \
                    "voice" if x.startswith("[голос") else "text"
                out.append(Msg(len(out), t + 1 + j, name, "" if kind != "text" else x, kind))
        return out
    real = analyze(as_msgs("real", who), who) if results else {}
    bot = analyze(as_msgs("bot", "bot"), "bot") if results else {}
    rows = compare(real, bot) if results else []
    scores = [it["score"] for it in results if it.get("score")]
    return {"n": len(results), "judge": round(sum(scores) / len(scores), 2) if scores else None,
            "style": round(100 * sum(r[3] for r in rows) / len(rows)) if rows else None,
            "rows": rows, "items": results, "real_stats": real, "bot_stats": bot}


def report(res: dict) -> str:
    L = [f"# Похожесть на настоящую переписку: {res['n']} моментов · {res.get('model', '')} · судья {res.get('judge_model', '')} · ${sum((res.get('cost') or {}).values()):.3f}",
         f"**Оценка судьи: {res['judge']}/5** · письмо: {res['style']}% признаков совпадает", "",
         "| признак | она | бот | |", "|---|---|---|---|"]
    L += [f"| {k} | {a} | {b} | {'✅' if ok else '❌'} |" for k, a, b, ok in res["rows"]]
    L.append("")
    for it in sorted(res["items"], key=lambda x: x.get("score") or 0):
        L += [f"## {it.get('score', '?')}/5 · {it['when']}" + (f" — {it['why']}" if it.get("why") else ""),
              *(f"> {c}" for c in it["context"]), "", "**он:** " + " / ".join(it["his"]),
              "**она:** " + " / ".join(it["real"]), "**бот:** " + (" / ".join(it["bot"]) or "(промолчал)"), ""]
    return "\n".join(L) + "\n"
