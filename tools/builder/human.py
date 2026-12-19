"""Судья «живой ли человек»: по НАСТОЯЩЕЙ переписке из базы персоны, без её карточки и правил.

  python -m tools.builder human x --persona <id> [--hours 24] [--judge provider:model] [--out build/human]

sim проверяет, следует ли персона своей карточке. Этот судья карточки не видит: читает её чаты за последние часы как
посторонний человек и отвечает, похоже ли это на живого человека в мессенджере, — не тупит ли (странные вопросы, мимо
контекста), смешно ли на самом деле, нет ли шаблонов (одна и та же конструкция раз за разом), выглядит ли флирт живым.
Имена в чатах заменяются на «он» / «A», «B»…; база только читается.
"""
from __future__ import annotations

import json
import re
import sqlite3
import time

from app.llm.base import ChatRequest, LLMError

JUDGE = """Перед тобой кусок НАСТОЯЩЕЙ переписки в Telegram. «она» — девушка лет 20 (на самом деле бот, но тебе важно одно:
можно ли это заметить). Ты не знаешь её правил и не оцениваешь их — только как это читается со стороны.
{where}
Её реплики пронумерованы [1], [2]… Пометки в квадратных скобках ([стикер: …], [гифка: …], [фото: …]) — что она отправила.
Будь придирчивым, как девушка, которая подозревает, что ей пишет бот. Типичные палева: отбивать его же слово
(«wow what», «bold consumption is…», «only for me? …»), дежурные подколы вместо реакции, вопросы невпопад, ответ на
старое сообщение, говорить сама с собой, объяснять свои стикеры/промахи, одинаковые концовки («huh», «tho»).
Оцени по 1–5 (5 — ни одного палева на весь кусок; обычный неплохой бот — 3; найди минимум 3 худших реплики):
- human: не отличить от живой девушки (тон, длина, реакции, своя жизнь, инициатива);
- sense: понимает контекст — отвечает на то, что спросили, не задаёт странных/невпопад вопросов, не теряет нить,
  стикеры/гифки по смыслу, не комментирует свои же промахи;
- funny: действительно смешно и разнообразно, а не плоско, не дежурные подколы и не «отбить его же словами»;
- warmth: тепло и флирт звучат живо, а не как шаблон «дерзкой девушки»;
- variety: нет повторяющихся конструкций и фраз-паразитов;
- overall.
Верни строго JSON: {{"human":n,"sense":n,"funny":n,"warmth":n,"variety":n,"overall":n,
"bot":[{{"n":номер,"why":"что выдаёт бота / тупо / не смешно — коротко"}}] (до 6 худших),
"patterns":["повторяющийся приём или фраза, которая палит бота", ...] (до 4),
"good":"одной фразой, что звучит живо"}}"""

AXES = ("human", "sense", "funny", "warmth", "variety", "overall")


def _json(text: str) -> dict:
    m = re.search(r"\{.*\}", text or "", re.S)
    try:
        return json.loads(m.group(0)) if m else {}
    except json.JSONDecodeError:
        return {}


def chats(db_path: str, owner: int, hours: float, min_hers: int = 6, max_lines: int = 90) -> list[dict]:
    """Чаты за последние hours: [{"kind": "личка с ним"|"личка"|"группа", "lines": [...], "n": реплик персоны}]."""
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    since = time.time() - hours * 3600
    rows = con.execute("SELECT chat_id, direction, sender_id, text FROM messages WHERE ts>=? ORDER BY ts", (since,)).fetchall()
    con.close()
    by: dict[int, list] = {}
    for chat, d, sender, text in rows:
        by.setdefault(chat, []).append((d, sender, (text or "").strip()))
    out = []
    for chat, msgs in by.items():
        if sum(1 for d, _, t in msgs if d == "out" and t) < min_hers:
            continue
        group = chat < 0
        alias: dict[int, str] = {}
        lines, n = [], 0
        for d, sender, t in msgs[-max_lines:]:
            if not t:
                continue
            t = " ".join(t.split())[:400]
            if d == "out":
                n += 1
                lines.append(f"[{n}] она: {t}")
                continue
            if not group:
                who = "он"
            elif sender == owner:
                who = "он (её парень/создатель)"
            else:
                who = alias.setdefault(sender, chr(ord("A") + len(alias) % 26))
            lines.append(f"{who}: {t}")
        kind = "группа" if group else ("личка с ним" if chat == owner else "личка")
        out.append({"chat": chat, "kind": kind, "lines": lines, "n": n})
    return out


def lines(convo: list[tuple[str, str]]) -> list[str]:
    """Разговор из sim ((«он»|«она», текст)) — в строки судьи с номерами реплик персоны."""
    out, n = [], 0
    for who, t in convo:
        if who == "она":
            n += 1
            out.append(f"[{n}] она: {t}")
        else:
            out.append(f"он: {t}")
    return out


async def judge(llm, chat: dict) -> dict:
    where = {"группа": "Это групповой чат: несколько людей, она одна из участников.",
             "личка с ним": "Это личка с парнем, с которым у неё флирт.",
             "личка": "Это личка со знакомым."}[chat["kind"]]
    try:
        r = await llm.chat(ChatRequest(system=JUDGE.format(where=where), max_tokens=4000, reasoning="low",
                                       messages=[{"role": "user", "content": "\n".join(chat["lines"])}]), role="judge")
    except LLMError as ex:
        return {"error": str(ex)}
    j = _json(r.text)
    j["cost"] = float((r.usage or {}).get("cost") or 0)
    return j


async def run(cfg, hours: float = 24, judge_model: str = "", log=print) -> dict:
    from app.llm.router import LLM
    d = cfg.data
    models = d.setdefault("models", {})
    models["judge"] = judge_model or models.get("judge") or models.get("service") or models.get("chat")
    llm = LLM(cfg.get("providers"), models)
    owner = int(cfg.owner_id or 0)
    res = []
    for c in chats(cfg.get("paths.db"), owner, hours):
        log(f"… {c['kind']}: {c['n']} её реплик")
        j = await judge(llm, c)
        res.append({**c, "judge": j})
    avg = {}
    for a in AXES:
        v = [float(x["judge"][a]) for x in res if isinstance(x["judge"].get(a), (int, float))]
        avg[a] = round(sum(v) / len(v), 2) if v else None
    return {"name": cfg.get("persona.name", "она"), "hours": hours, "judge_model": models["judge"], "avg": avg,
            "chats": res, "cost": round(sum(x["judge"].get("cost", 0) for x in res), 4)}


def report(res: dict) -> str:
    a = res["avg"]
    L = [f"# Живая ли она: {res['name']} · последние {res['hours']:g} ч · судья {res['judge_model']} · ${res['cost']:.3f}", "",
         " · ".join(f"{k} {a[k]}" for k in AXES if a.get(k) is not None), ""]
    for c in res["chats"]:
        j = c["judge"]
        L.append(f"## {c['kind']} ({c['n']} её реплик) — " + " · ".join(f"{k} {j.get(k)}" for k in AXES))
        if j.get("error"):
            L += [f"ошибка судьи: {j['error']}", ""]
            continue
        hers = {int(m.group(1)): m.group(2) for m in (re.match(r"\[(\d+)\] она: (.*)", x) for x in c["lines"]) if m}
        for b in j.get("bot") or []:
            try:
                k = int(b.get("n"))
            except (TypeError, ValueError):
                k = 0
            L.append(f"- [{k}] «{hers.get(k, '?')[:140]}» — {b.get('why', '')}")
        if j.get("patterns"):
            L.append("- **шаблоны:** " + "; ".join(j["patterns"]))
        if j.get("good"):
            L.append(f"- **живо:** {j['good']}")
        L.append("")
    return "\n".join(L)
