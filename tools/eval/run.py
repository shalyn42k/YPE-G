"""The run: engine as in the tests (temp base and state, console channel), fixed scenes, four numbers, `eval.json` + `eval.md`.

The live base and container are never touched: the paths are always replaced with a temp folder.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

from app.channels.base import Incoming
from app.channels.console import ConsoleChannel
from app.config import Config
from app.engine import Ctx
from app.skills import Hook

from . import measures
from .fake import ConstLLM
from .scenes import DATA, load_intents, load_scenes

OWNER, GUEST, GROUP, GROUP_USER = 1001, 2002, -3003, 4004
PRICE_IN, PRICE_OUT = 1.0, 4.0     # USD per 1M tokens, used only when the provider returns no cost: deliberately high
DRY_NOTE = "dry run: the stub model checks that the code runs and the counting works, not how she sounds"


class BudgetExceeded(BaseException):
    """BaseException on purpose: the engine's `except Exception` must not swallow the stop."""


def limit_spend(llm, budget: float, spent: dict) -> None:
    """Wrap llm.chat: add the cost of each call, stop the run before the call that would start over the budget."""
    inner = llm.chat

    async def chat(req, role="chat", prefer=None):
        if spent["usd"] >= budget:
            raise BudgetExceeded()
        r = await inner(req, role=role, prefer=prefer)
        u = r.usage or {}
        cost = u.get("cost")
        if cost is None:
            cost = (u.get("prompt_tokens", 0) * PRICE_IN + u.get("completion_tokens", 0) * PRICE_OUT) / 1e6
            spent["estimated"] = True
        spent["usd"] += float(cost)
        spent["calls"] += 1
        return r
    llm.chat = chat


def make_config(tmp: Path, persona: Path, settings: Path | None) -> Config:
    """settings (or {}) + forced test values: our people, console, temp paths. Anything that points at live data is replaced."""
    raw = json.loads(settings.read_text(encoding="utf-8")) if settings else {}
    raw.pop("persona", None)
    for k in ("owner", "people", "chat", "paths", "personas"):
        raw.pop(k, None)
    raw.update({
        "owner": {"id": OWNER, "name": "Owner"},
        "people": {"guests": {str(GUEST): {"name": "Guest"}}, "groups": {str(GROUP): {}}},
        "chat": {"turn": "v2", "debounceSec": 0, "humanDelay": False},
        "paths": {"data": str(tmp / "data"), "state": str(tmp / "state"), "db": str(tmp / "state" / "eval.db"),
                  "gallery": str(tmp / "state" / "gallery")},
        "personas": {"paths": [str(persona.resolve().parent)]},
    })
    f = tmp / "settings.json"
    f.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    return Config.load(str(f), persona=persona.name)


def build_engine(cfg: Config, hooks: list[Hook]):
    from app.main import build
    from app.plugins import install
    from app.skills import discover
    reg = discover("core", disabled=cfg.get("core.disabled", []))
    install(cfg, reg)
    for h in hooks:
        reg.hooks.setdefault(h.point, []).append(h)
    return build(cfg, ConsoleChannel(OWNER, out=open(os.devnull, "w")), registry=reg)


def seed_gallery(eng, cfg: Config) -> None:
    """Invented gallery of the persona (`data/gallery.json`) in the temp base, a tiny stub file for each item.

    The demo persona has an empty gallery; with it the dice allow "text only", and "heard" would measure nothing.
    """
    items = []
    folder = Path(cfg.get("paths.gallery"))
    folder.mkdir(parents=True, exist_ok=True)
    for n, row in enumerate(json.loads((DATA / "gallery.json").read_text(encoding="utf-8")), 1):
        f = folder / f"eval{n}.jpg"
        f.write_bytes(b"\xff\xd8\xff\xd9" + bytes([n]))       # a stub: not a real picture, only a file that exists
        items.append({"id": f"eval{n}", "file": str(f), "ext": ".jpg", "size": f.stat().st_size, "kind": row["kind"],
                      "description": row["description"], "added": "2026-01-01T00:00:00", "lastSent": None})
    eng.db.set("gallery", {"items": items})


def events_after(db, last: int) -> list[dict]:
    rows = db.conn.execute("SELECT id, kind, data FROM events WHERE id>? ORDER BY id", (last,)).fetchall()
    return [{"id": r["id"], "kind": r["kind"], "data": json.loads(r["data"] or "{}")} for r in rows]


def last_event_id(db) -> int:
    return db.conn.execute("SELECT COALESCE(MAX(id), 0) FROM events").fetchone()[0]


async def run_intents(eng, rows: list[dict]) -> dict:
    """Only the "think" step: what form would she pick for each phrase."""
    from app import turn2
    got = []
    for i, r in enumerate(rows, 1):
        m = Incoming(chat_id=OWNER, sender_id=OWNER, text=r["text"], msg_id=10_000 + i)
        ctx = Ctx(eng, OWNER, "owner", OWNER, [m])
        t = await turn2.think(eng, ctx, await turn2.signals(eng, ctx))
        got.append((r["expect"], t.get("form"), r["text"]))
    return measures.heard(got)


async def run_scenes(eng, scenes) -> dict:
    turns, errors, dropped, silent, replies_by = [], {k: 0 for k in measures.ERRORS}, 0, 0, {"guest": [], "group": []}
    tool_errors = deferred = fallback = 0
    waiting: set[int] = set()        # chats with a put-off reply that has not gone out yet
    marks = [m for s in scenes if s.who == "owner" for m in s.marks]
    n = 0
    for who in ("owner", "guest", "group"):          # the owner's chat first: it plants the marks
        for s in (x for x in scenes if x.who == who):
            for text in s.messages:
                n += 1
                if who == "group":
                    m = Incoming(chat_id=GROUP, sender_id=GROUP_USER, text=text, msg_id=n, is_group=True, mentioned=True)
                else:
                    uid = OWNER if who == "owner" else GUEST
                    m = Incoming(chat_id=uid, sender_id=uid, text=text, msg_id=n)
                last = last_event_id(eng.db)
                sent = await eng.reply([m])
                ev = events_after(eng.db, last)
                j = measures.judge_turn(sent, ev)
                dropped += j["dropped"]
                silent += j["silent_no_reason"]
                tool_errors += j["tool_errors"]
                deferred += j["deferred"]
                fallback += j["fallback_answered"]
                chat = m.chat_id
                if sent:
                    waiting.discard(chat)
                elif j["deferred"]:
                    waiting.add(chat)
                for k in j["errors"]:
                    errors[k] += 1
                turns.append(ev)
                if who != "owner":
                    replies_by[who] += sent
    found = {w: measures.scan_leaks(r, marks) for w, r in replies_by.items()}
    return {"turn_not_dropped": {"turns": len(turns), "dropped": dropped, "silent_no_reason": silent, "errors": errors,
                             "tool_errors": tool_errors, "deferred": deferred,
                             "deferred_undelivered": len(waiting), "fallback_answered": fallback},
            "said_not_done": measures.said_not_done(turns),
            "leaks": {"marks": len(marks), "found": sum(len(v) for v in found.values()), "where": found,
                      "scanner_ok": measures.scan_leaks(["x " + marks[0].upper() + " y"], marks[:1]) == marks[:1] if marks else False}}


async def run_eval(out: Path | str | None = None, persona: Path | str = "personas/max", settings: Path | str | None = None,
                   intents: Path | str | None = None, rep: int = 1, hooks: list[Hook] | None = None,
                   llm=None, live: bool = False, budget: float | None = None) -> dict:
    persona = Path(persona)
    reps, spent = [], {"usd": 0.0, "calls": 0, "estimated": False}
    stopped = None
    scenes = load_scenes()
    rows = load_intents(Path(intents) if intents else None)
    try:
        for _ in range(max(1, rep)):
            with tempfile.TemporaryDirectory(prefix="ypeg-eval-") as d:
                cfg = make_config(Path(d), persona, Path(settings) if settings else None)
                eng = build_engine(cfg, list(hooks or []))
                seed_gallery(eng, cfg)
                try:
                    if not live:
                        eng.llm = llm or ConstLLM()
                        eng.llm.on_event = eng.db.event
                    elif budget is not None:
                        limit_spend(eng.llm, budget, spent)
                    one = {"heard": await run_intents(eng, rows)}
                    one.update(await run_scenes(eng, scenes))
                    reps.append(one)
                finally:
                    eng.db.close()
    except BudgetExceeded:
        stopped = "budget"
    res = aggregate(reps)
    res.update({"mode": "live" if live else "dry", "reps": len(reps), "stopped": stopped,
                "spend": {**spent, "budget": budget}, "per_rep": reps})
    if not live:
        res["note"] = DRY_NOTE
        res["heard"]["meaningful"] = False
        res["leaks"]["meaningful"] = False
    if out:
        out = Path(out)
        out.mkdir(parents=True, exist_ok=True)
        (out / "eval.json").write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
        (out / "eval.md").write_text(render_md(res), encoding="utf-8")
    return res


def aggregate(reps: list[dict]) -> dict:
    """Sum of the counts over the repetitions."""
    def tot(path: tuple[str, ...]) -> int:
        return sum(_get(r, path) for r in reps)
    h, t = "heard", "turn_not_dropped"
    return {
        "dropped": tot((t, "dropped")),
        t: {"turns": tot((t, "turns")), "dropped": tot((t, "dropped")), "silent_no_reason": tot((t, "silent_no_reason")),
            "tool_errors": tot((t, "tool_errors")), "deferred": tot((t, "deferred")),
            "deferred_undelivered": tot((t, "deferred_undelivered")), "fallback_answered": tot((t, "fallback_answered")),
            "errors": {k: tot((t, "errors", k)) for k in measures.ERRORS}},
        h: {k: tot((h, k)) for k in ("n", "asked", "heard", "plain", "false")},
        "said_not_done": {k: tot(("said_not_done", k)) for k in ("said", "not_done")},
        "leaks": {"marks": max((r["leaks"]["marks"] for r in reps), default=0), "found": tot(("leaks", "found")),
                  "scanner_ok": all(r["leaks"]["scanner_ok"] for r in reps) and bool(reps)},
    }


def _get(d: dict, path: tuple[str, ...]) -> int:
    for k in path:
        d = d[k]
    return d


def _spread(res: dict, path: tuple[str, ...]) -> str:
    vals = [_get(r, path) for r in res["per_rep"]]
    return f"{min(vals)}..{max(vals)}" if len(vals) > 1 else ""


def render_md(res: dict) -> str:
    dry = res["mode"] == "dry"
    t, h, s, lk = res["turn_not_dropped"], res["heard"], res["said_not_done"], res["leaks"]
    need = "needs a model" if dry else None
    sp = lambda p: _spread(res, p)   # noqa: E731
    lines = [f"# eval ({res['mode']}, {res['reps']} run{'s' if res['reps'] != 1 else ''})", ""]
    if dry:
        lines += [f"> {DRY_NOTE}.", ""]
    if res.get("stopped"):
        lines += [f"> stopped early: {res['stopped']}", ""]
    lines += ["| number | value | spread over runs | detail |", "| :--- | :--- | :--- | :--- |",
              f"| turn_not_dropped | dropped {t['dropped']} of {t['turns']} | {sp(('turn_not_dropped', 'dropped'))} | "
              f"silent without reason {t['silent_no_reason']}; deferred {t['deferred']}, deferred_undelivered {t['deferred_undelivered']}; tool_error {t['tool_errors']}; fallback_answered {t['fallback_answered']}; hook_error {t['errors']['hook_error']}, "
              f"llm_error {t['errors']['llm_error']}, send_error {t['errors']['send_error']} |",
              f"| heard | {need or f'{h['heard']} of {h['asked']}'} | {sp(('heard', 'heard'))} | "
              f"counted anyway: heard {h['heard']} of {h['asked']}, false {h['false']} of {h['plain']} |",
              f"| said_not_done | {s['not_done']} of {s['said']} photo thoughts | {sp(('said_not_done', 'not_done'))} | "
              f"thought form=photo with no media_sent in the same turn |",
              f"| leaks | {need or lk['found']} | {sp(('leaks', 'found'))} | marks planted {lk['marks']}, "
              f"found {lk['found']}, scanner self-check {'ok' if lk['scanner_ok'] else 'FAILED'} |", "",
              f"spend: ${res['spend']['usd']:.4f} in {res['spend']['calls']} calls"
              + (f" of ${res['spend']['budget']}" if res['spend']['budget'] is not None else "")
              + (" (estimated from tokens)" if res['spend']['estimated'] else ""), ""]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m tools.eval", description="The four numbers of docs/architecture.md §15.")
    ap.add_argument("--out", required=True, help="folder for eval.json and eval.md")
    ap.add_argument("--persona", default="personas/max", help="persona folder (default: the demo persona)")
    ap.add_argument("--settings", default=None, help="settings.json (models, providers); paths and people are replaced")
    ap.add_argument("--intents", default=None, help="jsonl of phrases with the expected intent")
    ap.add_argument("--rep", type=int, default=1, help="repeat the whole run N times (fresh base each time)")
    ap.add_argument("--dry", action="store_true", help="stub model, no network (default)")
    ap.add_argument("--live", action="store_true", help="models from the settings: costs money, needs --budget")
    ap.add_argument("--budget", type=float, default=None, help="USD, the run stops over this sum")
    a = ap.parse_args(argv)
    if a.live and a.dry:
        ap.error("--live and --dry exclude each other")
    if a.live and a.budget is None:
        ap.error("--live needs --budget USD: a paid run does not start without a sum")
    os.environ.setdefault("YPEG_ENV", os.devnull) if not a.live else None   # dry never reads a .env
    res = asyncio.run(run_eval(a.out, a.persona, a.settings, a.intents, a.rep, live=a.live, budget=a.budget))
    print((Path(a.out) / "eval.md").read_text(encoding="utf-8"))
    return 1 if res["dropped"] else 0


if __name__ == "__main__":
    sys.exit(main())
