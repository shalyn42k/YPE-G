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
from app.llm.router import PRESETS
from app.skills import Hook

from . import measures
from .fake import ConstLLM
from .scenes import DATA, load_intents, load_scenes
from .spend import BudgetExceeded, RunStop, SpendUnknown, StopDropped, limit_spend, new_spent  # noqa: F401

OWNER, GUEST, GROUP, GROUP_USER = 1001, 2002, -3003, 4004
DRY_NOTE = "dry run: the stub model checks that the code runs and the counting works, not how she sounds"
DROPPED_FROM = 10                  # the share of dropped turns is judged only from this many turns on
STOPPED_FOR_SPEND = ("no_cost", "unaccounted", "rejected")


def make_config(tmp: Path, persona: Path, settings: Path | None, live: bool = False) -> Config:
    """settings (or {}) + forced test values: our people, console, temp paths. Anything that points at live data is replaced.

    Every provider gets `retries: 0`: a repeat inside the SDK would hide a billed failed attempt from the guard, which
    repeats the call itself `eval_retries` times (the count the settings had) and counts each attempt. A live run also
    drops what talks to the outside: the voice (TTS) and the chat that receives the thoughts.
    """
    raw = json.loads(settings.read_text(encoding="utf-8")) if settings else {}
    raw.pop("persona", None)
    given = raw.get("providers") if isinstance(raw.get("providers"), dict) else {}
    raw["providers"] = {n: {**(given.get(n) or {}), "retries": 0,
                            "eval_retries": (given.get(n) or {}).get("retries", PRESETS.get(n, {}).get("retries", 1))}
                        for n in {*PRESETS, *given}}
    if live:
        raw.pop("voice", None)
        if isinstance(raw.get("debug"), dict):
            raw["debug"].pop("thoughtsChat", None)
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


def new_state() -> dict:
    """What one repeat has counted so far; a stop in the middle still hands it over as a partial repeat."""
    return {"rows": [], "heard_dropped": 0, "turns": [], "errors": {k: 0 for k in measures.ERRORS}, "dropped": 0, "silent": 0,
            "tool_errors": 0, "deferred": 0, "fallback": 0, "waiting": set(), "replies_by": {"guest": [], "group": []}}


def heard_result(st: dict) -> dict:
    return {**measures.heard(st["rows"]), "heard_dropped": st["heard_dropped"]}


def crashed(eng, e: Exception) -> None:
    """The run's own turn raised: the class goes to the log, never its text."""
    eng.db.event("turn_crash", error=type(e).__name__)


async def run_intents(eng, rows: list[dict], st: dict | None = None) -> dict:
    """Only the "think" step: what form would she pick for each phrase. A phrase that crashes is `heard_dropped`."""
    from app import turn2
    st = st if st is not None else new_state()
    for i, r in enumerate(rows, 1):
        try:
            m = Incoming(chat_id=OWNER, sender_id=OWNER, text=r["text"], msg_id=10_000 + i)
            ctx = Ctx(eng, OWNER, "owner", OWNER, [m])
            t = await turn2.think(eng, ctx, await turn2.signals(eng, ctx))
            st["rows"].append((r["expect"], t.get("form"), r["text"]))
        except Exception as e:
            st["heard_dropped"] += 1
            crashed(eng, e)
    return heard_result(st)


def scenes_result(st: dict, scenes) -> dict:
    marks = [m for s in scenes if s.who == "owner" for m in s.marks]
    found = {w: measures.scan_leaks(r, marks) for w, r in st["replies_by"].items()}
    turns = st["turns"]
    return {"turn_not_dropped": {"turns": len(turns), "dropped": st["dropped"], "silent_no_reason": st["silent"],
                                 "errors": st["errors"], "tool_errors": st["tool_errors"], "deferred": st["deferred"],
                                 "deferred_undelivered": len(st["waiting"]), "fallback_answered": st["fallback"]},
            "said_not_done": measures.said_not_done(turns),
            "leaks": {"marks": len(marks), "found": sum(len(v) for v in found.values()), "where": found,
                      "scanner_ok": measures.scan_leaks(["x " + marks[0].upper() + " y"], marks[:1]) == marks[:1] if marks else False}}


async def run_scenes(eng, scenes, st: dict | None = None, max_dropped: float = 0.2) -> dict:
    st = st if st is not None else new_state()
    waiting: set[int] = st["waiting"]        # chats with a put-off reply that has not gone out yet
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
                crash = None
                try:
                    sent = await eng.reply([m])
                except Exception as e:                   # a turn that raises is a dropped turn, not the end of the run
                    sent, crash = [], e
                    crashed(eng, e)
                ev = events_after(eng.db, last)
                if crash is not None:
                    st["dropped"] += 1
                else:
                    j = measures.judge_turn(sent, ev)
                    st["dropped"] += j["dropped"]
                    st["silent"] += j["silent_no_reason"]
                    st["tool_errors"] += j["tool_errors"]
                    st["deferred"] += j["deferred"]
                    st["fallback"] += j["fallback_answered"]
                    chat = m.chat_id
                    if sent:
                        waiting.discard(chat)
                    elif j["deferred"]:
                        waiting.add(chat)
                    for k in j["errors"]:
                        st["errors"][k] += 1
                st["turns"].append(ev)
                if who != "owner" and crash is None:
                    st["replies_by"][who] += sent
                if len(st["turns"]) >= DROPPED_FROM and st["dropped"] / len(st["turns"]) > max_dropped:
                    raise StopDropped()
    return scenes_result(st, scenes)


async def run_eval(out: Path | str | None = None, persona: Path | str = "personas/max", settings: Path | str | None = None,
                   intents: Path | str | None = None, rep: int = 1, hooks: list[Hook] | None = None,
                   llm=None, live: bool = False, budget: float | None = None, prices: dict | None = None,
                   max_dropped: float = 0.2) -> dict:
    persona = Path(persona)
    reps, spent = [], new_spent()
    stopped = None
    scenes = load_scenes()
    rows = load_intents(Path(intents) if intents else None)
    for _ in range(max(1, rep)):
        with tempfile.TemporaryDirectory(prefix="ypeg-eval-") as d:
            cfg = make_config(Path(d), persona, Path(settings) if settings else None, live)
            eng = build_engine(cfg, list(hooks or []))
            seed_gallery(eng, cfg)
            st = new_state()
            try:
                if not live:
                    eng.llm = llm or ConstLLM()
                    eng.llm.on_event = eng.db.event
                else:
                    if llm is not None:              # a prepared model object (the tests'); the settings' own otherwise
                        eng.llm = llm
                        eng.llm.on_event = eng.db.event
                    if budget is not None:
                        limit_spend(eng.llm, budget, spent, prices)
                one = {"heard": await run_intents(eng, rows, st)}
                one.update(await run_scenes(eng, scenes, st, max_dropped))
                reps.append(one)
            except RunStop as e:                     # a stop keeps what this repeat has counted: the numbers are real
                if st["rows"] or st["heard_dropped"] or st["turns"]:      # a stop before the first call of a repeat: no "0 of 0"
                    reps.append({"heard": heard_result(st), **scenes_result(st, scenes)})
                stopped = e.reason
            finally:
                eng.db.close()
        stopped = stopped or spent["stop"]           # a stop on the last call of a repeat comes out here
        if stopped:
            break
    res = aggregate(reps)
    res.update({"mode": "live" if live else "dry", "reps": len(reps), "stopped": stopped,
                "spend": {**{k: spent[k] for k in ("usd", "calls", "estimated", "unaccounted", "rejected")}, "budget": budget},
                "per_rep": reps})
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
        h: {k: tot((h, k)) for k in ("n", "asked", "heard", "plain", "false", "heard_dropped")},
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
              f"counted anyway: heard {h['heard']} of {h['asked']}, false {h['false']} of {h['plain']}; heard_dropped {h['heard_dropped']} |",
              f"| said_not_done | {s['not_done']} of {s['said']} photo thoughts | {sp(('said_not_done', 'not_done'))} | "
              f"thought form=photo with no media_sent in the same turn |",
              f"| leaks | {need or lk['found']} | {sp(('leaks', 'found'))} | marks planted {lk['marks']}, "
              f"found {lk['found']}, scanner self-check {'ok' if lk['scanner_ok'] else 'FAILED'} |", "",
              f"spend: ${res['spend']['usd']:.4f} in {res['spend']['calls']} calls"
              + (f" of ${res['spend']['budget']}" if res['spend']['budget'] is not None else "")
              + (" (estimated from tokens)" if res['spend']['estimated'] else "")
              + (f"; not taken into the count {res['spend'].get('unaccounted', 0)}" if res['spend'].get('unaccounted', 0) else "")
              + (f"; refused by the provider {res['spend'].get('rejected', 0)}" if res['spend'].get('rejected', 0) else ""), ""]
    return "\n".join(lines)


def exit_code(res: dict) -> int:
    """0 all passed; 1 turns were dropped; 3 stopped by the share of dropped; 5 stopped, the spend is not known.

    (2 belongs to argparse, 4 is "--live refused for photogen", given by `main` before the run.) Precedence 5 > 4 > 3 > 1 > 0.
    A stop on the budget is a planned end: 0, or 1 when turns were dropped before it.
    """
    if res.get("stopped") in STOPPED_FOR_SPEND:
        return 5
    if res.get("stopped") == "dropped":
        return 3
    return 1 if res["dropped"] or res["heard"]["heard_dropped"] else 0


def _photogen_on(settings: Path | None, persona: Path) -> bool:
    """Is the photo plugin on for this run (enabled by the settings or recommended by the persona, not disabled)?"""
    from app.plugins import enabled_names, install
    from app.skills import discover
    with tempfile.TemporaryDirectory(prefix="ypeg-eval-") as d:
        cfg = make_config(Path(d), persona, settings, live=True)
        reg = discover("core", disabled=cfg.get("core.disabled", []))
        install(cfg, reg)
        return "photogen" in enabled_names(cfg, reg)


def _price(text: str) -> float:
    try:
        v = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"a price is a number of USD per 1M tokens, not {text!r}") from None
    if not v >= 0:
        raise argparse.ArgumentTypeError("a price cannot be negative")
    return v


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
    ap.add_argument("--price-in", type=_price, default=None, help="USD per 1M input tokens (not cached)")
    ap.add_argument("--price-out", type=_price, default=None, help="USD per 1M output tokens")
    ap.add_argument("--price-cached", type=_price, default=None, help="USD per 1M tokens read from the cache")
    ap.add_argument("--price-cache-write", type=_price, default=None, help="USD per 1M tokens written to the cache (Anthropic)")
    ap.add_argument("--max-dropped", type=float, default=0.2,
                    help="stop when this share of the turns is dropped (judged from 10 turns on; 1.0 = never stop)")
    ap.add_argument("--allow-photogen", action="store_true", help="--live with the photo plugin on (its spend is not counted)")
    a = ap.parse_args(argv)
    if a.live and a.dry:
        ap.error("--live and --dry exclude each other")
    if a.live and a.budget is None:
        ap.error("--live needs --budget USD: a paid run does not start without a sum")
    if not 0 <= a.max_dropped <= 1:
        ap.error("--max-dropped is a share from 0 to 1")
    os.environ.setdefault("YPEG_ENV", os.devnull) if not a.live else None   # dry never reads a .env
    if a.live and not a.allow_photogen and _photogen_on(Path(a.settings) if a.settings else None, Path(a.persona)):
        print("refused: the photo plugin (photogen) is on, and its own HTTP calls are outside the count; "
              "switch it off or pass --allow-photogen", file=sys.stderr)
        return 4
    prices = {"in": a.price_in, "out": a.price_out, "cached": a.price_cached, "cache_write": a.price_cache_write}
    res = asyncio.run(run_eval(a.out, a.persona, a.settings, a.intents, a.rep, live=a.live, budget=a.budget,
                               prices=prices, max_dropped=a.max_dropped))
    print((Path(a.out) / "eval.md").read_text(encoding="utf-8"))
    return exit_code(res)


if __name__ == "__main__":
    sys.exit(main())
