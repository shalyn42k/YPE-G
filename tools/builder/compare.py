"""Похожесть, шаг 1: сравнить статистику настоящего человека (stats.json) с тем, как пишет бот (его база).

Берёт исходящие сообщения бота в одном чате (по умолчанию — с владельцем) за последние N часов.
Читает базу только на чтение — можно запускать при работающем боте.
"""
from __future__ import annotations

import sqlite3
import time

from tools.builder.parse import Msg
from tools.builder.stats import analyze

# признак → насколько можно отличаться (во сколько раз / на сколько п.п.), чтобы считать «похоже»
TOL = {"words_median": ("x", 1.5), "words_p90": ("x", 1.5), "one_word_%": ("pp", 8), "over_15_words_%": ("pp", 3),
       "msgs_per_burst_avg": ("x", 1.4), "with_comma_%": ("pp", 8), "end_dot_%": ("pp", 5), "ellipsis_%": ("pp", 3),
       "question_%": ("pp", 5), "all_caps_%": ("pp", 3), "mat_%": ("pp", 5), "emoji_%": ("pp", 4), "laugh_%": ("pp", 3),
       "starts_lowercase_%": ("pp", 15)}


def bot_msgs(db: str, chat: int, hours: float) -> list[Msg]:
    c = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    c.row_factory = sqlite3.Row
    rows = c.execute("SELECT tg_id, ts, direction, text, reply_to FROM messages WHERE chat_id=? AND ts>? ORDER BY ts",
                     (chat, time.time() - hours * 3600)).fetchall()
    out = []
    for i, r in enumerate(rows):
        t = r["text"] or ""
        kind = "text"
        if t.startswith("["):
            kind = next((k for p, k in (("[стикер", "sticker"), ("[гифк", "gif"), ("[голос", "voice"), ("[фото", "photo"),
                                         ("[мем", "photo"), ("[картин", "photo")) if t.startswith(p)), "file")
        out.append(Msg(r["tg_id"] or -i, r["ts"], "bot" if r["direction"] == "out" else "him", t, kind, r["reply_to"]))
    return out


def compare(real: dict, bot: dict) -> list[tuple[str, float, float, bool]]:
    out = []
    for k, (mode, tol) in TOL.items():
        a, b = real["text"].get(k, 0) or 0, bot["text"].get(k, 0) or 0
        ok = (max(a, b) <= tol * max(min(a, b), 1)) if mode == "x" else abs(a - b) <= tol
        out.append((k, a, b, ok))
    return out


def run(real: dict, db: str, chat: int, hours: float) -> str:
    bot = analyze(bot_msgs(db, chat, hours), "bot")
    rows = compare(real, bot)
    score = round(100 * sum(r[3] for r in rows) / len(rows))
    L = [f"# Похожесть письма: {score}% признаков совпадает", f"бот: {bot['messages']} сообщений за {hours:g} ч; человек: {real['messages']}", "",
         "| признак | человек | бот | |", "|---|---|---|---|"]
    L += [f"| {k} | {a} | {b} | {'✅' if ok else '❌'} |" for k, a, b, ok in rows]
    L += ["", f"Смех: {', '.join(real['laughs'][:5])} | бот: {', '.join(bot['laughs'][:5]) or '—'}",
          f"Эмодзи: {', '.join(real['emoji_top'][:6])} | бот: {', '.join(bot['emoji_top'][:6]) or '—'}",
          f"Словечки бота: {', '.join(bot['words_distinct'][:15])}"]
    return "\n".join(L) + "\n"
