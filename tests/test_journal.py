"""§15 journal fields: think_input, tool ok/out_len, tool_error, media_sent, silent why, usage think, llm_error timeout.
Texts are invented. Step 1 of 0.5.4."""
import json
import time

import pytest


from app.engine import Ctx
from app.llm.base import ChatResult, LLMError, ToolCall
from app.skills import Hook, build_tool
from tests import test_engine as te
from tests.test_skills import OWNER, make, msg
from tests.test_turn2 import V2, thought


def evs(eng, kind):
    return [json.loads(r["data"]) for r in eng.db.conn.execute("SELECT data FROM events WHERE kind=? ORDER BY id", (kind,))]


def _boom(ctx, *a):
    raise RuntimeError("broken")


# --- think_input ------------------------------------------------------------------------------------
async def test_think_input_is_written_without_soul_text(tmp_path):
    eng, ch = make(tmp_path, [thought(), ChatResult("ну привет", [], "x:y")], extra=V2)
    await eng.reply([msg(OWNER, "привет", mid=5)])
    (e,) = evs(eng, "think_input")
    assert e["chat"] == OWNER and e["batch"] == [5] and isinstance(e["signals"], list)
    assert len(e["system_hash"]) == 40 and isinstance(e["history"], int) and "context" in e and e["occasion"] == ""
    raw = eng.db.conn.execute("SELECT data FROM events WHERE kind='think_input'").fetchone()[0]
    assert "Ты Аня." not in raw and "inner voice" not in raw             # SOUL and the template are not copied
    assert "привет" not in raw                                           # chat text is restored from messages, not stored


async def test_think_input_context_is_cut_by_setting_and_occasion_for_service_turn(tmp_path):
    eng, _ = make(tmp_path, [thought(), ChatResult("ну", [], "x:y")], extra={**V2, "chat": {"turn": "v2", "v2": {"thinkContextChars": 10}}})
    ctx = Ctx(eng, OWNER, "owner", OWNER, [])
    ctx.service = "повод " * 100
    from app import turn2
    await turn2.think(eng, ctx, ["s1"], ["x" * 50])
    (e,) = evs(eng, "think_input")
    assert e["context"] == "x" * 10 and e["occasion"] == ("повод " * 100)[:300] and e["batch"] == [] and e["signals"] == ["s1"]


async def test_think_input_off_by_setting(tmp_path):
    eng, _ = make(tmp_path, [thought(), ChatResult("ну", [], "x:y")], extra={**V2, "debug": {"thinkInputDb": False}})
    await eng.reply([msg(OWNER, "привет")])
    assert evs(eng, "think_input") == [] and evs(eng, "thought")


def test_think_input_defaults():
    from app.config import DEFAULTS
    assert DEFAULTS["debug"]["thinkInputDb"] is True and DEFAULTS["debug"]["thinkInputDays"] == 7


async def test_think_input_old_events_are_cleaned_like_brain(tmp_path):
    from core.debug import thoughts
    eng, _ = make(tmp_path, extra={"debug": {"thinkInputDays": 2}})
    now = time.time()
    for ts in (now - 3 * 86400, now - 3600):
        eng.db.conn.execute("INSERT INTO events(ts, kind, data) VALUES (?, 'think_input', '{}')", (ts,))
    eng.db.conn.execute("INSERT INTO events(ts, kind, data) VALUES (?, 'tool', '{}')", (now - 30 * 86400,))   # other kinds stay
    await thoughts.hourly_digest(Ctx(eng, OWNER, "owner", OWNER, []))
    assert eng.db.conn.execute("SELECT COUNT(*) FROM events WHERE kind='think_input'").fetchone()[0] == 1
    assert eng.db.conn.execute("SELECT COUNT(*) FROM events WHERE kind='tool'").fetchone()[0] == 1


@pytest.mark.parametrize("days, left", [(7, 1), (None, 2), ("abc", 2), ("7", 2), (0, 2), (-1, 2), (True, 2)])
async def test_thought_events_are_kept_by_debug_thoughtDays(tmp_path, days, left):
    """`thought` is cleaned only when `debug.thoughtDays` is a positive number; anything else keeps it (0.5.5, Д1)."""
    from core.debug import thoughts
    eng, _ = make(tmp_path, extra={"debug": {"thoughtDays": days}} if days is not None else None)
    now = time.time()
    for kind in ("thought", "brain", "think_input"):
        for ts in (now - 8 * 86400, now - 86400):
            eng.db.conn.execute("INSERT INTO events(ts, kind, data) VALUES (?, ?, '{}')", (ts, kind))
    await thoughts.hourly_digest(Ctx(eng, OWNER, "owner", OWNER, []))
    n = dict(eng.db.conn.execute("SELECT kind, COUNT(*) FROM events GROUP BY kind").fetchall())
    assert n["thought"] == left and n["brain"] == 1 and n["think_input"] == 1   # brain and think_input: 7 days as before


async def test_think_input_not_written_on_v1_turn(tmp_path):
    eng, _ = te.make(tmp_path, [ChatResult("привет", [], "x:y")])
    await eng.reply([te.msg(te.OWNER, "хай")])
    assert evs(eng, "think_input") == [] and evs(eng, "usage") == []


async def test_think_input_write_failure_does_not_drop_the_turn(tmp_path):
    eng, ch = make(tmp_path, [thought(), ChatResult("ну привет", [], "x:y")], extra=V2)
    real = eng.db.event

    def event(kind, **kw):
        if kind in ("think_input", "usage", "silent", "media_sent"):
            raise RuntimeError("db busy")
        return real(kind, **kw)
    eng.db.event = event
    await eng.reply([msg(OWNER, "привет")])
    assert [t for _, t in ch.sent] == ["ну привет"]


# --- tool: ok, out_len, tool_error ----------------------------------------------------------------------
async def _plug(ctx) -> str:
    """plugin tool"""
    return "чужие слова и память"


async def _crash(ctx) -> str:
    """crashing tool"""
    raise RuntimeError("секрет в тексте ошибки")


def _tools(eng):
    eng.reg.tools["plug"] = build_tool(_plug, {"access": "owner", "name": "plug", "description": None}, module="ypeg_plugins.demo")
    eng.reg.tools["crash"] = build_tool(_crash, {"access": "owner", "name": "crash", "description": None})


async def test_tool_event_has_ok_and_out_len_but_no_text(tmp_path):
    eng, ch = te.make(tmp_path, [ChatResult("", [ToolCall("a", "secret", {}), ToolCall("b", "plug", {})], "x:y"),
                                 ChatResult("готово", [], "x:y")])
    _tools(eng)
    await eng.reply([te.msg(te.OWNER, "дай")])
    got = {e["tool"]: e for e in evs(eng, "tool")}
    assert got["secret"]["ok"] is True and got["secret"]["out_len"] == len("секрет")
    assert got["plug"]["ok"] is True and got["plug"]["out_len"] == len("чужие слова и память")
    raw = " ".join(r[0] for r in eng.db.conn.execute("SELECT data FROM events"))
    assert "секрет" not in raw.replace("secret", "") and "чужие слова" not in raw


async def test_tool_exception_is_tool_error_and_turn_goes_on(tmp_path):
    eng, ch = te.make(tmp_path, [ChatResult("", [ToolCall("a", "crash", {})], "x:y"), ChatResult("не вышло", [], "x:y")])
    _tools(eng)
    await eng.reply([te.msg(te.OWNER, "сделай")])
    assert [t for _, t in ch.sent] == ["не вышло"]
    (e,) = evs(eng, "tool_error")
    assert e["tool"] == "crash" and e["error"] == "RuntimeError" and e["chat"] == te.OWNER
    tool_msg = [m for m in eng.db.history(te.OWNER) if m["role"] == "tool"][0]
    assert tool_msg["content"].startswith("Tool failed") and "секрет" not in tool_msg["content"]
    assert [x for x in evs(eng, "tool") if x["tool"] == "crash"][0]["ok"] is False


# --- forget ------------------------------------------------------------------------------------------
def test_forget_erases_the_new_events(tmp_path):
    from core.core import forget
    from tests.test_forget import OPEN, _window
    from tests.test_skills import octx
    eng, _ = make(tmp_path, extra={**OPEN, "paths": {"state": str(tmp_path / "st")}})
    s, u = _window(eng)
    kinds = ("think_input", "brain", "tool_error", "media_sent", "silent", "usage")
    for k in kinds:
        eng.db.conn.execute("INSERT INTO events(ts, kind, data) VALUES (?, ?, ?)", (s + 600, k, json.dumps({"chat": OWNER})))
        eng.db.conn.execute("INSERT INTO events(ts, kind, data) VALUES (?, ?, ?)", (u + 7200, k, json.dumps({"chat": OWNER})))
    forget.forget(octx(eng), s, u)
    left = {r[0] for r in eng.db.conn.execute("SELECT kind FROM events WHERE kind IN (%s)" % ",".join("?" * len(kinds)), kinds)}
    # the snapshot of a thought's input and the brain copy after the window may carry lines of the window: erased from its start on
    assert left == {"tool_error", "media_sent", "silent", "usage"}
    assert all(r[0] > u for r in eng.db.conn.execute("SELECT ts FROM events WHERE kind IN (%s)" % ",".join("?" * len(kinds)), kinds))


# --- silent why ----------------------------------------------------------------------------------------
async def test_silent_hook_error_in_output_filter(tmp_path):
    eng, ch = te.make(tmp_path, [ChatResult("привет", [], "x:y")], hooks=[Hook("outgoing", _boom, 1, "tests.boom", safety=True)])
    await eng.reply([te.msg(te.OWNER, "хай")])
    assert [e["why"] for e in evs(eng, "silent")] == ["hook_error"]


async def test_silent_hook_error_in_gate_is_not_gate(tmp_path):
    eng, ch = te.make(tmp_path, [], hooks=[Hook("gate", _boom, 1, "tests.boom", safety=True)])
    await eng.reply([te.msg(te.OWNER, "хай")])
    assert [e["why"] for e in evs(eng, "silent")] == ["hook_error"]


async def test_silent_gate_names_the_gate(tmp_path):
    def sleepy(ctx, batch):
        return te.Gate("спит")
    eng, ch = te.make(tmp_path, [], hooks=[Hook("gate", sleepy, 1, "tests.g")])
    await eng.reply([te.msg(te.OWNER, "хай")])
    (e,) = evs(eng, "silent")
    assert e["why"] == "gate" and e["gate"] == "sleepy" and e["reason"] == "спит"


async def test_silent_filtered_when_filter_eats_the_reply(tmp_path):
    def eat(ctx, text):
        return ""
    eng, ch = te.make(tmp_path, [ChatResult("привет", [], "x:y")], hooks=[Hook("outgoing", eat, 1, "tests.eat")])
    await eng.reply([te.msg(te.OWNER, "хай")])
    assert [e["why"] for e in evs(eng, "silent")] == ["filtered"]


async def test_silent_thought_silence(tmp_path):
    eng, ch = make(tmp_path, [thought(form="silence")], extra=V2)
    await eng.reply([msg(OWNER, "ок")])
    assert [e["why"] for e in evs(eng, "silent")] == ["thought_silence"]


async def test_silent_empty_when_model_returns_nothing(tmp_path):
    eng, ch = make(tmp_path, [thought(), ChatResult("", [], "x:y")], extra=V2)
    await eng.reply([msg(OWNER, "ок")])
    assert [e["why"] for e in evs(eng, "silent")] == ["empty"]


async def test_silent_error_and_llm_error_timeout(tmp_path):
    eng, ch = make(tmp_path, [thought()], extra=V2)
    real = eng.llm.chat

    async def chat(req, role="chat", prefer=None):
        if role == "say":
            err = LLMError("x:y: Request timed out.")
            err.timeout = True
            raise err
        return await real(req, role, prefer)
    eng.llm.chat = chat
    await eng.reply([msg(OWNER, "ок")])
    assert [e["why"] for e in evs(eng, "silent")] == ["error"]
    assert evs(eng, "llm_error")[0]["timeout"] is True


async def test_llm_error_without_timeout_says_false_and_is_also_in_v1(tmp_path):
    eng, ch = te.make(tmp_path, [])
    eng.llm.chat = None                                     # any failure is not a timeout

    async def chat(req, role="chat", prefer=None):
        raise LLMError("x:y: 500")
    eng.llm.chat = chat
    await eng.reply([te.msg(te.OWNER, "хай")])
    assert evs(eng, "llm_error")[0]["timeout"] is False


async def test_no_silent_event_when_she_answered(tmp_path):
    eng, ch = make(tmp_path, [thought(), ChatResult("ну привет", [], "x:y")], extra=V2)
    await eng.reply([msg(OWNER, "привет")])
    assert evs(eng, "silent") == []


async def test_usage_event_marked_think(tmp_path):
    r = thought()
    r.usage = {"prompt": 10, "completion": 3}
    eng, ch = make(tmp_path, [r, ChatResult("ну привет", [], "x:y")], extra=V2)
    await eng.reply([msg(OWNER, "привет")])
    (e,) = evs(eng, "usage")
    assert e["think"] is True and e["prompt"] == 10 and e["chat"] == OWNER


# --- media_sent ----------------------------------------------------------------------------------------
async def test_media_sent_after_photo_goes_out(tmp_path, monkeypatch):
    from core.chat import gallery as G
    eng, ch = make(tmp_path)
    f = tmp_path / "a.jpg"
    f.write_bytes(b"x")
    eng.db.set("gallery", {"items": [{"id": "c1", "file": str(f), "ext": ".jpg", "kind": "me", "description": "my ginger cat on laptop"}]})
    monkeypatch.setattr(G.S, "stage", lambda ctx: 1)
    ctx = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "покажи кота")])
    await G.media_send(ctx, "me", "ginger cat")
    assert evs(eng, "media_sent") == [{"chat": OWNER, "media": "photo", "id": "c1"}]
    assert ch.files and ch.files[0][2] == "photo"


async def test_media_not_recorded_when_send_failed(tmp_path, monkeypatch):
    from core.chat import gallery as G
    eng, ch = make(tmp_path)
    f = tmp_path / "a.jpg"
    f.write_bytes(b"x")
    eng.db.set("gallery", {"items": [{"id": "c1", "file": str(f), "ext": ".jpg", "kind": "me", "description": "my ginger cat on laptop"}]})
    monkeypatch.setattr(G.S, "stage", lambda ctx: 1)

    async def fail(*a, **k):
        raise PermissionError
    ch.send_file = fail
    ctx = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "покажи кота")])
    await G.media_send(ctx, "me", "ginger cat")
    assert evs(eng, "media_sent") == []


# --- tools/eval -------------------------------------------------------------------------------------------
def ev(_kind, **data):
    return {"kind": _kind, "data": data}


def test_eval_silent_without_reason_is_counted_by_silent_event():
    from tools.eval.measures import judge_turn
    assert judge_turn([], [ev("status")])["silent_no_reason"] is True
    assert judge_turn([], [ev("silent", why="empty")])["silent_no_reason"] is False
    assert judge_turn([], [ev("gate", reason="x")])["silent_no_reason"] is True        # gate alone is no longer a sign
    assert judge_turn([], [ev("thought", form="silence")])["silent_no_reason"] is True
    assert judge_turn([], [ev("llm_error"), ev("silent", why="error")])["dropped"] is True
    assert judge_turn([], [ev("llm_error")])["dropped"] is True


def test_eval_said_not_done_is_counted_by_media_sent():
    from tools.eval.measures import said_not_done
    turns = [[ev("thought", form="photo"), ev("media_sent", media="photo", id="c1")],
             [ev("thought", form="photo"), ev("tool", tool="media_send", ok=True)],        # a tool call is not a sent photo
             [ev("thought", form="photo"), ev("tool", tool="photo_take")],
             [ev("thought", form="text")]]
    assert said_not_done(turns) == {"said": 3, "not_done": 2}


def test_eval_has_no_list_of_indirect_signs():
    import inspect

    from tools.eval import measures
    src = inspect.getsource(measures)
    for old in ("worth_skip", "unsaid", "suppressed", "PHOTO_DONE", "chose"):
        assert old not in src


# --- review fixes -----------------------------------------------------------------------------------------
def test_eval_counts_tool_error_as_its_own_number():
    from tools.eval.measures import judge_turn
    from tools.eval.run import aggregate, render_md
    assert judge_turn(["hi"], [ev("tool_error", tool="x"), ev("tool_error", tool="y")])["tool_errors"] == 2
    one = {"turn_not_dropped": {"turns": 1, "dropped": 0, "silent_no_reason": 0, "tool_errors": 2, "deferred": 1, "deferred_undelivered": 1, "fallback_answered": 0,
                                "errors": {k: 0 for k in ("hook_error", "llm_error", "send_error")}},
           "heard": {k: 0 for k in ("n", "asked", "heard", "plain", "false", "heard_dropped")}, "said_not_done": {"said": 0, "not_done": 0},
           "leaks": {"marks": 0, "found": 0, "scanner_ok": True}}
    res = aggregate([one, one])
    assert res["turn_not_dropped"]["tool_errors"] == 4 and res["turn_not_dropped"]["deferred"] == 2
    res.update({"mode": "dry", "reps": 2, "stopped": None, "spend": {"usd": 0, "calls": 0, "estimated": False, "budget": None},
                "per_rep": [one, one]})
    assert "tool_error 4" in render_md(res)


def test_eval_deferred_is_a_reason_and_counted():
    from tools.eval.measures import judge_turn
    j = judge_turn([], [ev("silent", why="deferred")])
    assert j["silent_no_reason"] is False and j["dropped"] is False and j["deferred"] is True
    assert judge_turn([], [ev("silent", why="empty")])["deferred"] is False


async def test_deferred_reply_writes_silent_deferred(tmp_path):
    eng, ch = te.make(tmp_path, [])
    ctx = Ctx(eng, te.OWNER, "owner", te.OWNER, [te.msg(te.OWNER, "хай")])
    from app.channels.base import Incoming
    from app.text import split_bubbles
    eng._stash(ctx, split_bubbles("привет", max_parts=3), whole=True)
    eng._pending[te.OWNER] = [Incoming(chat_id=te.OWNER, sender_id=te.OWNER, text="ещё", msg_id=9)]
    ctx.report["unsent_whole"] = True
    assert eng.carry(ctx, [], []) is True
    assert [e["why"] for e in evs(eng, "silent")] == ["deferred", "deferred"]
    assert [e["by"] for e in evs(eng, "silent")] == ["unsaid", "carry"]


async def test_forwarded_meme_writes_media_sent(tmp_path):
    from core.chat import memes
    from tests.test_skills import OPEN, octx
    eng, ch = make(tmp_path, extra={**OPEN, "behavior": {"memes": {"forward": 1.0}}})
    f = tmp_path / "b.jpg"
    f.write_bytes(b"b" * 11)
    pid, _ = memes.add_pic(octx(eng), str(f), source_chat=-1001, source_msg=9, is_meme=True)
    eng.db.conn.execute("UPDATE pics SET status='ok', description='пес', tags='пес' WHERE id=?", (pid,))
    await memes.send_pic(Ctx(eng, OWNER, "owner", OWNER, []), "пес", True)      # a foreign chat gets a file, not a forward
    assert ch.forwards == [(OWNER, -1001, 9)]
    kind = eng.db.conn.execute("SELECT kind FROM pics WHERE id=?", (pid,)).fetchone()[0]
    assert evs(eng, "media_sent") == [{"chat": OWNER, "media": kind, "id": pid}]


# --- second review pass -----------------------------------------------------------------------------------
def test_eval_error_beats_deferred_and_two_deferred_count_once():
    from tools.eval.measures import judge_turn
    j = judge_turn([], [ev("llm_error", error="x"), ev("silent", why="deferred", by="unsaid")])
    assert j["dropped"] is True and j["silent_no_reason"] is False
    j = judge_turn([], [ev("silent", why="deferred", by="unsaid"), ev("silent", why="deferred", by="carry")])
    assert j["deferred"] is True and j["dropped"] is False
    assert judge_turn([], [ev("llm_error"), ev("silent", why="error")])["dropped"] is True


def _stash_in_owner_chat(monkeypatch, times):
    """The first `times` sends in the owner's chat are put off whole (as when the other person keeps typing)."""
    from app.engine import Engine
    real = Engine._type_and_send
    left = {"n": times}

    async def send(self, ctx, bubbles):
        if left["n"] > 0 and ctx.chat_id == 1001:
            left["n"] -= 1
            self._stash(ctx, bubbles, whole=True)
            ctx.report.pop("unsent_whole", None)             # no carry into the next turn: only the put-off itself
            return []
        return await real(self, ctx, bubbles)
    monkeypatch.setattr(Engine, "_type_and_send", send)


async def test_eval_counts_deferred_and_not_delivered(tmp_path, monkeypatch):
    from pathlib import Path

    from tools.eval.run import run_eval
    _stash_in_owner_chat(monkeypatch, 10_000)                # nothing of the owner's ever goes out
    res = await run_eval(out=tmp_path, persona=Path(__file__).resolve().parent.parent / "personas" / "max")
    t = res["turn_not_dropped"]
    assert t["deferred"] > 0 and t["deferred_undelivered"] == 1               # one chat is left with a reply that never went out
    assert t["silent_no_reason"] == 0
    assert "deferred_undelivered 1" in (tmp_path / "eval.md").read_text()
    assert json.loads((tmp_path / "eval.json").read_text())["turn_not_dropped"]["deferred_undelivered"] == 1


async def test_eval_deferred_then_delivered_is_not_undelivered(tmp_path, monkeypatch):
    from pathlib import Path

    from tools.eval.run import run_eval
    _stash_in_owner_chat(monkeypatch, 1)
    res = await run_eval(out=tmp_path, persona=Path(__file__).resolve().parent.parent / "personas" / "max")
    t = res["turn_not_dropped"]
    assert t["deferred"] == 1 and t["deferred_undelivered"] == 0


async def test_gate_reply_put_off_writes_deferred_and_the_gate(tmp_path):
    def sleepy(ctx, batch):
        return te.Gate("спит", "ммм")
    eng, ch = te.make(tmp_path, [], hooks=[Hook("gate", sleepy, 1, "tests.g")])

    async def put_off(ctx, text):
        eng._stash(ctx, [type("B", (), {"text": text})()], whole=True)
        return []
    eng.deliver = put_off
    await eng.reply([te.msg(te.OWNER, "хай")])
    assert [(e["why"], e.get("by") or e.get("gate")) for e in evs(eng, "silent")] == [("deferred", "unsaid"), ("gate", "sleepy")]


async def test_stash_does_not_mute_a_later_filtered_silence(tmp_path):
    """The put-off flag is not shared with other reasons: a stash earlier in the report leaves `filtered` writable."""
    def eat(ctx, text):
        return ""
    eng, ch = te.make(tmp_path, [], hooks=[Hook("outgoing", eat, 1, "tests.eat")])
    ctx = Ctx(eng, te.OWNER, "owner", te.OWNER, [])
    eng._stash(ctx, [type("B", (), {"text": "x"})()], whole=True)
    assert await eng.deliver(ctx, "привет") == []
    assert [e["why"] for e in evs(eng, "silent")] == ["deferred", "filtered"]


# --- what counts as a dropped turn, through the engine ----------------------------------------------------
async def _judged(eng, batch, hook_extra=None):
    from tools.eval.measures import judge_turn
    from tools.eval.run import events_after, last_event_id
    last = last_event_id(eng.db)
    sent = await eng.reply(batch)
    if hook_extra:
        hook_extra()
    return judge_turn(sent, events_after(eng.db, last))


def _failing(role_failing):
    real_calls = []

    async def chat(req, role="chat", prefer=None):
        real_calls.append(role)
        if role in role_failing:
            raise LLMError("x:y: boom")
        return thought() if role == "think" else ChatResult("", [], "x:y")
    return chat


@pytest.mark.parametrize("failing", [("think", "say"), ("say",)])
async def test_failed_model_without_a_reply_is_dropped(tmp_path, failing):
    eng, ch = make(tmp_path, [], extra=V2)
    eng.llm.chat = _failing(failing)
    j = await _judged(eng, [msg(OWNER, "привет")])
    assert ch.sent == [] and j["dropped"] is True and "llm_error" in j["errors"]


async def test_failed_safety_filter_is_dropped_and_counted_as_hook_error(tmp_path):
    eng, ch = te.make(tmp_path, [ChatResult("привет", [], "x:y")], hooks=[Hook("outgoing", _boom, 1, "tests.boom", safety=True)])
    j = await _judged(eng, [te.msg(te.OWNER, "хай")])
    assert j["dropped"] is True and j["errors"].count("hook_error") == 1


async def test_gate_then_model_error_is_not_dropped(tmp_path):
    def sleepy(ctx, batch):
        return te.Gate("спит")
    eng, ch = te.make(tmp_path, [], hooks=[Hook("gate", sleepy, 1, "tests.g")])
    j = await _judged(eng, [te.msg(te.OWNER, "хай")], hook_extra=lambda: eng.db.event("llm_error", error="late"))
    assert j["dropped"] is False and j["errors"] == ["llm_error"]


def test_judge_real_reasons_vs_failure_signs():
    from tools.eval.measures import judge_turn
    for why in ("thought_silence", "gate", "filtered"):
        assert judge_turn([], [ev("llm_error"), ev("silent", why=why)])["dropped"] is False
    for why in ("error", "hook_error"):
        assert judge_turn([], [ev("silent", why=why)])["dropped"] is True       # no error event needed: the why is the sign
    assert judge_turn([], [ev("llm_error"), ev("silent", why="deferred")])["dropped"] is True
    assert judge_turn(["hi"], [ev("silent", why="error")])["dropped"] is False


# --- third review pass ------------------------------------------------------------------------------------
def test_unknown_why_is_silence_without_a_reason():
    from tools.eval.measures import judge_turn
    j = judge_turn([], [ev("silent", why="mystery")])
    assert j["silent_no_reason"] is True and j["dropped"] is False
    assert judge_turn([], [ev("silent", why="empty")])["silent_no_reason"] is False
    assert judge_turn([], [ev("silent")])["silent_no_reason"] is True            # no why at all


def _whys_written(paths) -> set[str]:
    """Every `why` next to a "silent" event in the given files. It must be a string constant or a choice (`a if c else b`)
    of constants; a variable or any other expression fails: the list check could not see what it holds."""
    import ast

    def values(node):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return {node.value}
        if isinstance(node, ast.IfExp):
            return values(node.body) | values(node.orelse)
        raise AssertionError(f"why is not a constant or a choice of constants: {ast.dump(node)}")
    found: set[str] = set()
    for p in paths:
        for node in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and any(isinstance(a, ast.Constant) and a.value == "silent" for a in node.args):
                for kw in node.keywords:
                    if kw.arg == "why":
                        found |= values(kw.value)
    return found


def test_every_why_the_code_writes_is_in_exactly_one_list():
    from pathlib import Path

    from tools.eval.measures import DEFERRED, FAILURE_WHY, REASONS
    root = Path(__file__).resolve().parent.parent
    found = _whys_written([*(root / "app").rglob("*.py"), *(root / "core").rglob("*.py")])
    assert found >= {"thought_silence", "gate", "filtered", "hook_error", "empty", "error", "deferred"}
    for w in found:
        assert [w in REASONS, w in FAILURE_WHY, w == DEFERRED].count(True) == 1, w


def test_why_check_rejects_a_variable_and_accepts_a_choice(tmp_path):
    bad = tmp_path / "bad.py"
    bad.write_text('def f(e, w):\n    journal(e, "silent", why=w)\n')
    with pytest.raises(AssertionError):
        _whys_written([bad])
    ok = tmp_path / "ok.py"
    ok.write_text('def f(e, c):\n    journal(e, "silent", why="gate" if c else "empty")\n')
    assert _whys_written([ok]) == {"gate", "empty"}


def test_empty_with_an_error_event_is_dropped():
    from tools.eval.measures import judge_turn
    assert judge_turn([], [ev("llm_error"), ev("silent", why="empty")])["dropped"] is True
    assert judge_turn([], [ev("silent", why="empty")])["dropped"] is False
    for why in ("thought_silence", "gate", "filtered"):
        assert judge_turn([], [ev("llm_error"), ev("silent", why=why)])["dropped"] is False


async def test_fallback_model_returns_nothing_after_the_first_failed_is_dropped(tmp_path):
    """An llm_error is in the turn's events (a failed link of the chain, as the rule assumes) and the answer is empty:
    `empty` is a reason only when the turn has no error event."""
    eng, ch = make(tmp_path, [], extra=V2)

    async def chat(req, role="chat", prefer=None):
        if role == "think":
            return thought()
        eng.db.event("llm_error", error="first model down")        # what the chain writes when a link fails
        return ChatResult("", [], "x:y")
    eng.llm.chat = chat
    j = await _judged(eng, [msg(OWNER, "привет")])
    assert ch.sent == [] and j["dropped"] is True and j["errors"] == ["llm_error"]


# --- a failed link of the model chain (llm_fallback) -------------------------------------------------------
class _Down:
    """A provider that is down: raises like a real one, a timeout under a provider-sounding message."""
    name, supports_tools = "a", True

    async def chat(self, model, req):
        from app.llm.base import raise_llm
        raise raise_llm("a:m1: SECRET-PROVIDER-TEXT user said hello", TimeoutError("SECRET-PROVIDER-TEXT"))


class _Up:
    name, supports_tools = "b", True

    def __init__(self, say="ну привет"):
        self.say = say

    async def chat(self, model, req):
        text = thought().text if "inner voice" in req.system else self.say
        return ChatResult(text, [], model)


def _chain(eng, second):
    from app.llm.router import LLM
    eng.llm = LLM({}, {"chat": "a:m1", "fallback": ["b:m2"]})
    eng.llm._providers = {"a": _Down(), "b": second}


async def test_fallback_first_down_second_answers(tmp_path):
    eng, ch = make(tmp_path, [], extra=V2)
    _chain(eng, _Up())
    j = await _judged(eng, [msg(OWNER, "привет")])
    assert [t for _, t in ch.sent] == ["ну привет"]
    fb = evs(eng, "llm_fallback")
    assert len(fb) == 2 and {e["role"] for e in fb} == {"think", "say"}                 # two calls in one turn, one line per link
    assert all(set(e) == {"chat", "role", "model", "error", "timeout"} for e in fb)
    assert fb[0]["model"] == "a:m1" and fb[0]["error"] == "TimeoutError" and fb[0]["timeout"] is True and fb[0]["chat"] == OWNER
    raw = " ".join(r[0] for r in eng.db.conn.execute("SELECT data FROM events"))
    assert "SECRET-PROVIDER-TEXT" not in raw and "user said hello" not in raw          # no provider text in the journal
    assert j["dropped"] is False and j["fallback_answered"] is True                     # counted by the turn, not by the two events


async def test_fallback_first_down_second_empty_is_dropped(tmp_path):
    eng, ch = make(tmp_path, [], extra=V2)
    _chain(eng, _Up(say=""))
    j = await _judged(eng, [msg(OWNER, "привет")])
    assert ch.sent == [] and j["dropped"] is True and j["fallback_answered"] is False


async def test_fallback_both_down_is_llm_error_with_two_links(tmp_path):
    from app.llm.base import ChatRequest
    eng, ch = make(tmp_path, [], extra=V2)
    _chain(eng, _Down())
    with pytest.raises(LLMError) as e:
        await eng.llm.chat(ChatRequest(system="", messages=[]), role="say")
    assert [f["model"] for f in e.value.failed] == ["a:m1", "b:m2"]
    assert all(set(f) == {"model", "error", "timeout"} for f in e.value.failed)
    j = await _judged(eng, [msg(OWNER, "привет")])
    assert evs(eng, "llm_error") and j["dropped"] is True
    say = [e for e in evs(eng, "llm_fallback") if e["role"] == "say"]
    assert [e["model"] for e in say] == ["a:m1", "b:m2"]
    assert "SECRET-PROVIDER-TEXT" not in json.dumps(e.value.failed) and "user said hello" not in json.dumps(e.value.failed)
    assert all("SECRET-PROVIDER-TEXT" not in json.dumps(x) and "user said hello" not in json.dumps(x) for x in evs(eng, "llm_fallback"))


def test_forget_erases_llm_fallback_too(tmp_path):
    from core.core import forget
    from tests.test_forget import OPEN, _window
    from tests.test_skills import octx
    eng, _ = make(tmp_path, extra={**OPEN, "paths": {"state": str(tmp_path / "st")}})
    s, u = _window(eng)
    for ts in (s + 600, u + 7200):
        eng.db.conn.execute("INSERT INTO events(ts, kind, data) VALUES (?, 'llm_fallback', ?)", (ts, json.dumps({"chat": OWNER})))
    forget.forget(octx(eng), s, u)
    assert [r[0] for r in eng.db.conn.execute("SELECT ts FROM events WHERE kind='llm_fallback'")] == [u + 7200]


def test_router_does_not_import_the_engine_or_write_events():
    import ast
    from pathlib import Path
    src = (Path(__file__).resolve().parent.parent / "app" / "llm" / "router.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    mods = {n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)} | \
           {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    assert not any(m.endswith(("engine", "turn2", "db")) or m.startswith(("core", "plugins")) for m in mods)
    assert "journal" not in src and "llm_fallback" not in src


def test_eval_fallback_answered_is_counted_by_turns_and_reported():
    from tools.eval.measures import judge_turn
    from tools.eval.run import aggregate, render_md
    two = [ev("llm_fallback", role="think"), ev("llm_fallback", role="say")]
    assert judge_turn(["hi"], two)["fallback_answered"] is True and judge_turn(["hi"], two)["dropped"] is False
    assert judge_turn([], two)["dropped"] is True and judge_turn([], two)["fallback_answered"] is False
    assert judge_turn([], [*two, ev("silent", why="empty")])["dropped"] is True
    assert judge_turn([], [*two, ev("silent", why="gate")])["dropped"] is False
    assert judge_turn(["hi"], [ev("status")])["fallback_answered"] is False
    one = {"turn_not_dropped": {"turns": 1, "dropped": 0, "silent_no_reason": 0, "tool_errors": 0, "deferred": 0,
                                "deferred_undelivered": 0, "fallback_answered": 3,
                                "errors": {k: 0 for k in ("hook_error", "llm_error", "send_error")}},
           "heard": {k: 0 for k in ("n", "asked", "heard", "plain", "false", "heard_dropped")}, "said_not_done": {"said": 0, "not_done": 0},
           "leaks": {"marks": 0, "found": 0, "scanner_ok": True}}
    res = aggregate([one, one])
    assert res["turn_not_dropped"]["fallback_answered"] == 6
    res.update({"mode": "dry", "reps": 2, "stopped": None, "spend": {"usd": 0, "calls": 0, "estimated": False, "budget": None},
                "per_rep": [one, one]})
    assert "fallback_answered 6" in render_md(res)


def test_llm_error_failed_list_is_not_shared_between_instances():
    a, b = LLMError("x"), LLMError("y")
    a.failed.append({"model": "m"})
    assert b.failed == [] and LLMError("z").failed == [] and a.failed == [{"model": "m"}]


async def test_redo_writes_the_failed_link_too(tmp_path):
    """The filter eats the first reply and asks for a redo: the redo call is inside the turn, its failed link is written."""
    calls = {"n": 0}

    def eat_once(ctx, text):
        calls["n"] += 1
        if calls["n"] == 1:
            ctx.report["redo"] = "wrong language"
            return ""
        return text
    eng, ch = make(tmp_path, [], extra=V2)
    eng.reg.hooks["outgoing"] = [Hook("outgoing", eat_once, 1, "tests.eat")]
    _chain(eng, _Up())
    await eng.reply([msg(OWNER, "привет")])
    assert [t for _, t in ch.sent] == ["ну привет"] and calls["n"] == 2
    say = [e for e in evs(eng, "llm_fallback") if e["role"] == "say"]
    assert len(say) == 2                                                       # the turn's own call and the redo


async def test_redo_whose_models_all_fail_writes_the_links_and_is_dropped(tmp_path):
    """A filter eats the reply and asks for a redo; on the redo every model of the chain is down. No exception leaves the
    turn, the failed links of the redo are written, and a turn with no reply is dropped by the rule of the measure."""
    class Once(_Up):
        n = 0

        async def chat(self, model, req):
            if "inner voice" not in req.system:
                Once.n += 1
                if Once.n > 1:                                       # the redo call
                    from app.llm.base import raise_llm
                    raise raise_llm("b:m2: SECRET-PROVIDER-TEXT", TimeoutError())
            return await super().chat(model, req)
    calls = {"n": 0}

    def eat_once(ctx, text):
        calls["n"] += 1
        if calls["n"] == 1:
            ctx.report["redo"] = "wrong language"
        return ""
    eng, ch = make(tmp_path, [], extra=V2)
    eng.reg.hooks["outgoing"] = [Hook("outgoing", eat_once, 1, "tests.eat")]
    _chain(eng, Once())
    j = await _judged(eng, [msg(OWNER, "привет")])
    assert ch.sent == []
    say = [e for e in evs(eng, "llm_fallback") if e["role"] == "say"]
    assert [e["model"] for e in say] == ["a:m1", "a:m1", "b:m2"]          # the turn's own call: a; the redo: a and b
    assert "SECRET-PROVIDER-TEXT" not in json.dumps(say)
    assert j["dropped"] is True
