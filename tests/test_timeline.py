"""0.5.4 step 3 (docs/architecture.md §7, §18): one source of time facts (core/chat/timeline.py), pause marks in the
history, the filter that keeps a mark out of the reply. Invented stories: tests/data/timeline/*.json."""
import ast
import datetime as dt
import json
import re
import time
from pathlib import Path

import pytest

from app.config import DEFAULTS
from app.engine import Ctx
from app.llm.base import ChatResult
from tests.test_skills import make, msg
from tests.test_turn2 import V2, thought

ROOT = Path(__file__).resolve().parents[1]
STORIES = sorted((ROOT / "tests" / "data" / "timeline").glob("*.json"))
USER, OTHER, PRIVATE = 1001, 1002, 1001
MARK_RE = re.compile(r"⟪pause [^⟫\n]*⟫")


def ts_of(iso: str) -> float:
    return dt.datetime.fromisoformat(iso).timestamp()


def add(eng, chat, d, at, text="x", sender=None, **kw):
    return eng.db.add_message(chat, d, text, sender_id=sender if d == "in" else None, ts=at, **kw)


def owners(eng, chat=PRIVATE):
    """The stories are told by the owner's clock: that private chat is the owner's one."""
    eng.cfg.data["owner"]["id"] = chat
    return chat


def ctx_for(eng, chat=PRIVATE, user=USER):
    if chat > 0:
        owners(eng, chat)
    return Ctx(eng, chat, "owner" if chat > 0 else "guest", user, [])


def facts_of(eng, ctx):
    from core.chat import timeline
    return timeline.facts(ctx)


def load_story(tmp_path, path, monkeypatch, **cfg):
    s = json.loads(path.read_text())
    eng, _ = make(tmp_path, extra={"owner": {"tz": s["owner_tz"]}, "persona": {"tz": s["persona_tz"]}, **cfg})
    for m in s["messages"]:
        add(eng, s["chat"], m["dir"], ts_of(m["at"]), m["text"], m.get("sender"))
    monkeypatch.setattr("app.timeutil.clock", lambda: ts_of(s["now"]))
    return s, eng, ctx_for(eng, s["chat"], s["user"])


def test_there_are_eight_stories():
    assert len(STORIES) == 8


@pytest.mark.parametrize("path", STORIES, ids=lambda p: p.stem)
def test_facts_on_a_story(tmp_path, monkeypatch, path):
    s, eng, ctx = load_story(tmp_path, path, monkeypatch)
    f = facts_of(eng, ctx)
    want = s["expected"]
    assert f["first_today"] == want["first_today"]
    assert f["first_after_gap"] == want["first_after_gap"]
    assert f["since_last_min"] == want["since_last_min"]
    assert set(f) >= {"now_theirs", "now_mine"}


def test_gap_threshold_is_a_setting(tmp_path, monkeypatch):
    assert DEFAULTS["chat"]["timeline"]["gapMin"] == 30
    assert "gapMin" in (ROOT / "docs" / "setup.md").read_text()
    path = next(p for p in STORIES if p.stem.startswith("04_"))          # a pause of exactly 30 minutes
    s, eng, ctx = load_story(tmp_path, path, monkeypatch, chat={"timeline": {"gapMin": 31}})
    assert facts_of(eng, ctx)["first_after_gap"] is None
    src = (ROOT / "core" / "chat" / "timeline.py").read_text()
    assert not re.search(r"\b(30|1800)\b", src)                          # no threshold number in the code


def test_diverged_tables_facts_and_marks_both_follow_messages(tmp_path, monkeypatch):
    """Part of `messages` is erased, the `history` rows stay: facts() and the marks both follow messages, so no mark
    speaks of a pause that `messages` does not have."""
    from core.chat import timeline
    path = next(p for p in STORIES if p.stem.startswith("03_"))
    s, eng, ctx = load_story(tmp_path, path, monkeypatch)
    sid = eng.db.session(PRIVATE)
    for iso, who in (("2026-03-11T12:00:00+01:00", "user"), ("2026-03-11T12:05:00+01:00", "assistant"),
                     ("2026-03-11T13:00:00+01:00", "user"), ("2026-03-11T14:00:00+01:00", "assistant")):
        eng.db.conn.execute("INSERT INTO history(chat_id, session, msg, ts) VALUES (?,?,?,?)",
                            (PRIVATE, sid, json.dumps({"role": who, "content": "t"}), ts_of(iso)))
    eng.db.conn.execute("DELETE FROM messages WHERE ts>=?", (ts_of("2026-03-11T12:05:00+01:00"),))   # part erased
    f = facts_of(eng, ctx)
    assert f["first_after_gap"] is None and f["first_today"] == "them"
    assert timeline.pause_marks(ctx) == []                       # history has gaps, messages have none: no mark


def test_after_new_the_facts_are_the_same(tmp_path, monkeypatch):
    path = next(p for p in STORIES if p.stem.startswith("01_"))
    s, eng, ctx = load_story(tmp_path, path, monkeypatch)
    eng.db.append_history(PRIVATE, [{"role": "user", "content": "a"}])
    before = facts_of(eng, ctx)
    eng.db.new_session(PRIVATE)
    assert eng.db.history(PRIVATE) == []
    assert facts_of(eng, ctx) == before


NOW = ts_of("2026-03-11T12:00:00+01:00")


def _who_started(tmp_path, monkeypatch, rows):
    eng, _ = make(tmp_path, extra={"owner": {"tz": "Europe/Warsaw"}})
    for d, minute, text, kw in rows:
        add(eng, PRIVATE, d, NOW - 3600 + minute * 60, text, USER if d == "in" else None, **kw)
    monkeypatch.setattr("app.timeutil.clock", lambda: NOW)
    return facts_of(eng, ctx_for(eng))


def test_who_started_her_message_on_her_own_counts(tmp_path, monkeypatch):      # proactive / nudge / plugin
    f = _who_started(tmp_path, monkeypatch, [("out", 0, "заглянула", {}), ("in", 5, "привет", {})])
    assert f["first_today"] == "you"


def test_who_started_his_command_does_not_count(tmp_path, monkeypatch):
    f = _who_started(tmp_path, monkeypatch, [("in", 0, "/new", {}), ("out", 5, "привет", {}), ("in", 6, "о", {})])
    assert f["first_today"] == "you" and f["first_after_gap"] is None


def test_who_started_event_message_does_not_count(tmp_path, monkeypatch):
    f = _who_started(tmp_path, monkeypatch, [("in", 0, "[Событие: он вернулся]", {}), ("out", 5, "привет", {})])
    assert f["first_today"] == "you"


def test_who_started_his_media_in_brackets_is_his(tmp_path, monkeypatch):
    f = _who_started(tmp_path, monkeypatch, [("in", 0, "[photo]", {"media": [{"kind": "photo"}]}), ("out", 5, "о", {})])
    assert f["first_today"] == "them"


def test_who_started_forwarded_by_him_is_his(tmp_path, monkeypatch):
    f = _who_started(tmp_path, monkeypatch, [("in", 0, "«чьи-то слова», переслал", {"reply_to": 7}), ("out", 5, "о", {})])
    assert f["first_today"] == "them"


# --- marks in the history ---------------------------------------------------------------------------------------------
def put_history(eng, chat, rows):
    sid = eng.db.session(chat)
    eng.db.conn.execute("UPDATE sessions SET started=0 WHERE chat_id=?", (chat,))      # the rows are older than the session
    for at, role, text in rows:
        eng.db.conn.execute("INSERT INTO history(chat_id, session, msg, ts) VALUES (?,?,?,?)",
                            (chat, sid, json.dumps({"role": role, "content": text}), at))
        add(eng, chat, "in" if role == "user" else "out", at, text, USER)


def req_text(req):
    return "\n".join(m["content"] if isinstance(m["content"], str) else json.dumps(m["content"], ensure_ascii=False)
                     for m in req.messages)


def mark_rows(now, minutes):
    base = now - 7200                       # a turn writes its rows at one moment: the pause is between the turns
    return [(base, "user", "первое"), (base, "assistant", "ответ1"),
            (base + 60 * minutes, "user", "второе"), (base + 60 * minutes, "assistant", "ответ2")]


@pytest.mark.parametrize("minutes,marked", [(29, False), (30, True), (180, True)])
async def test_v2_say_has_mark_only_on_a_pause_of_30_minutes(tmp_path, minutes, marked):
    eng, ch = make(tmp_path, [thought(), ChatResult("ну давай", [], "x:y")], extra=V2)
    now = time.time()
    put_history(eng, PRIVATE, mark_rows(now, minutes))
    await eng.reply([msg(PRIVATE, "привет")])
    say = eng.llm.reqs[1]
    assert bool(MARK_RE.search(req_text(say))) is marked
    if marked:
        second = next(m for m in say.messages if "второе" in json.dumps(m, ensure_ascii=False))
        assert str(second["content"]).startswith("⟪pause ")
    assert all("ts" not in m for m in say.messages)


async def test_v2_say_and_think_get_time_facts_and_marks_v1_gets_none(tmp_path):
    eng, ch = make(tmp_path, [thought(), ChatResult("ну давай", [], "x:y")], extra=V2)
    now = time.time()
    put_history(eng, PRIVATE, mark_rows(now, 180))
    await eng.reply([msg(PRIVATE, "привет")])
    think, say = eng.llm.reqs
    assert "F0: since the last message in this chat" in say.messages[-1]["content"]
    assert "F0: since the last message in this chat" in think.messages[0]["content"]
    assert MARK_RE.search(think.messages[0]["content"])                  # `_chat()` of the think step marks the pause too
    assert think.messages[0]["content"].count("since the last message in this chat") == 1
    eng1, _ = make(tmp_path / "v1", [ChatResult("ну давай", [], "x:y")])
    put_history(eng1, PRIVATE, mark_rows(now, 180))
    await eng1.reply([msg(PRIVATE, "привет")])
    r = eng1.llm.reqs[0]
    assert "since the last message" not in req_text(r) + r.system and "⟪" not in req_text(r) + r.system


def test_db_history_with_ts_is_off_by_default(tmp_path):
    eng, _ = make(tmp_path)
    eng.db.append_history(PRIVATE, [{"role": "user", "content": "a"}])
    assert eng.db.history(PRIVATE) == [{"role": "user", "content": "a"}]
    assert eng.db.history(PRIVATE, with_ts=True)[0]["ts"] > 0


# --- the filter -------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("extra", [V2, None])
async def test_mark_never_reaches_the_text(tmp_path, extra):
    script = [thought(), ChatResult("ну ⟪pause 3 h · 14:05⟫ привет", [], "x:y")] if extra else \
        [ChatResult("ну ⟪pause 3 h · 14:05⟫ привет", [], "x:y")]
    eng, ch = make(tmp_path, script, extra=extra)
    await eng.reply([msg(PRIVATE, "привет")])
    assert ch.sent and all("⟪" not in t and "⟫" not in t for _, t in ch.sent)
    assert [json.loads(r["data"])["what"] for r in eng.db.events("suppressed")] == ["time_mark"]


def test_no_time_mark_is_an_ordinary_filter_and_regex_comes_from_the_template():
    from core.chat import timeline
    from tests.test_skills import make as mk  # noqa: F401
    assert timeline.TIME_MARK == "⟪pause {dur} · {hm}⟫"
    assert timeline.MARK_RX.fullmatch(timeline.TIME_MARK.format(dur="2 h 5 min", hm="09:41"))
    assert not timeline.MARK_RX.search("пауза в два часа")


async def test_no_time_mark_failure_sends_as_is_and_writes_hook_error(tmp_path, monkeypatch):
    from core.chat import timeline

    class Boom:
        def sub(self, *a, **k):
            raise RuntimeError("boom")

        def search(self, *a, **k):
            raise RuntimeError("boom")
    monkeypatch.setattr(timeline, "MARK_RX", Boom())
    eng, ch = make(tmp_path, [thought(), ChatResult("ну ⟪pause 3 h · 14:05⟫ привет", [], "x:y")], extra=V2)
    h = next(h for h in eng.reg.hooks_for("outgoing") if h.func.__name__ == "no_time_mark")
    assert h.safety is False
    await eng.reply([msg(PRIVATE, "привет")])
    assert [t for _, t in ch.sent] == ["ну ⟪pause 3 h · 14:05⟫ привет"]
    errs = [json.loads(r["data"]) for r in eng.db.events("hook_error")]
    assert errs and errs[0]["func"] == "no_time_mark" and errs[0]["safety"] is False


# --- one place for the time formatting --------------------------------------------------------------------------------
def test_perception_has_no_time_formatting_of_its_own():
    tree = ast.parse((ROOT / "core" / "core" / "signals.py").read_text())
    fn = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "perception")
    calls = {(getattr(c.func.value, "id", None), c.func.attr) for c in ast.walk(fn)
             if isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute)}
    assert ("S", "hm") not in calls and ("S", "weekday") not in calls and not any(a in ("hm", "weekday") for _, a in calls)


def test_perception_line_comes_from_facts(tmp_path, monkeypatch):
    from core.core.signals import perception
    path = next(p for p in STORIES if p.stem.startswith("02_"))
    s, eng, ctx = load_story(tmp_path, path, monkeypatch)
    out = perception(ctx)
    assert any(line.startswith("time: theirs ") for line in out)
    assert any("F0: since the last message in this chat: 15 min; F1: today's first message (before this one) — theirs, 08:50; "
               "F2: after the last pause of 10 h 50 min the chat was resumed by them at 08:50" in line for line in out)


def test_time_facts_hook_is_a_plain_note_not_replaced(tmp_path):
    from app.turn2 import REPLACED
    eng, _ = make(tmp_path)
    h = [h for h in eng.reg.hooks_for("notes") if h.func.__name__ == "time_facts"]
    assert len(h) == 1 and "time_facts" not in REPLACED and not h[0].safety


# --- the marks follow `messages` (history.ts is written at the end of a turn, silent turns write nothing) ---------------
def test_mark_text_is_the_pause_of_messages_even_if_a_silent_turn_sits_inside(tmp_path):
    from core.chat import timeline
    eng, _ = make(tmp_path, extra={"owner": {"tz": "Europe/Warsaw"}})
    t0 = ts_of("2026-03-11T08:00:00+01:00")
    add(eng, PRIVATE, "in", t0, "a", USER)
    add(eng, PRIVATE, "out", t0, "b")
    m = t0 + 4 * 3600                                           # he writes after 4 h; a silent turn: no history rows
    add(eng, PRIVATE, "in", m, "тихо", USER)
    n = m + 600
    add(eng, PRIVATE, "in", n, "ещё", USER)
    sid = eng.db.session(PRIVATE)
    eng.db.conn.execute("UPDATE sessions SET started=0 WHERE chat_id=?", (PRIVATE,))
    for at, role in ((t0 + 2, "user"), (t0 + 5, "assistant"), (n + 60, "user"), (n + 65, "assistant")):
        eng.db.conn.execute("INSERT INTO history(chat_id, session, msg, ts) VALUES (?,?,?,?)",
                            (PRIVATE, sid, json.dumps({"role": role, "content": "t"}), at))
    ctx = ctx_for(eng)
    assert timeline.pause_marks(ctx) == [(m, "⟪pause 4 h · 12:00⟫")]          # by messages, with his clock
    ctx.report["pause_marks"] = timeline.pause_marks(ctx)
    from app.turn2 import with_marks
    h = with_marks(eng, ctx)
    assert [x["content"] for x in h] == ["t", "t", "⟪pause 4 h · 12:00⟫\nt", "t"]     # on the first row after it


def test_no_pause_in_messages_means_no_mark_whatever_history_says(tmp_path):
    from core.chat import timeline
    eng, _ = make(tmp_path, extra={"owner": {"tz": "Europe/Warsaw"}})
    t0 = ts_of("2026-03-11T08:00:00+01:00")
    for i in range(5):                                          # a message every 20 minutes
        add(eng, PRIVATE, "in" if i % 2 == 0 else "out", t0 + i * 1200, "x", USER)
    sid = eng.db.session(PRIVATE)
    for at in (t0, t0 + 4800):                                  # but only two turns wrote history: 80 minutes apart
        eng.db.conn.execute("INSERT INTO history(chat_id, session, msg, ts) VALUES (?,?,?,?)",
                            (PRIVATE, sid, json.dumps({"role": "user", "content": "t"}), at))
    assert timeline.pause_marks(ctx_for(eng)) == []


@pytest.mark.parametrize("minutes,marked", [(29, False), (30, True), (31, True)])
def test_mark_threshold_edges_follow_messages(tmp_path, monkeypatch, minutes, marked):
    from core.chat import timeline
    eng, _ = make(tmp_path)
    t0 = ts_of("2026-03-11T08:00:00+01:00")
    monkeypatch.setattr("app.timeutil.clock", lambda: t0 + 3600)       # F2 is the last 16 hours: the clock must be near the rows
    add(eng, PRIVATE, "in", t0, "x", USER)
    add(eng, PRIVATE, "in", t0 + 60 * minutes, "y", USER)
    eng.db.session(PRIVATE)
    eng.db.conn.execute("UPDATE sessions SET started=0 WHERE chat_id=?", (PRIVATE,))
    got = timeline.pause_marks(ctx_for(eng))
    assert bool(got) is marked
    assert bool(facts_of(eng, ctx_for(eng))["first_after_gap"]) is marked      # the mark and the fact never disagree


def test_a_mark_waits_for_the_next_row_with_content(tmp_path):
    """The first row after the pause has no text (an assistant turn with tool calls): the mark goes to the next row."""
    eng, _ = make(tmp_path)
    ctx = ctx_for(eng)
    sid = eng.db.session(PRIVATE)
    rows = [(100.0, {"role": "assistant", "content": None, "tool_calls": [{"id": "1"}]}),
            (100.0, {"role": "tool", "content": "{}", "tool_call_id": "1"}),
            (100.0, {"role": "assistant", "content": "готово"})]
    for at, m in rows:
        eng.db.conn.execute("INSERT INTO history(chat_id, session, msg, ts) VALUES (?,?,?,?)",
                            (PRIVATE, sid, json.dumps(m), at))
    ctx.report["pause_marks"] = [(90.0, "⟪pause 3 h · 09:00⟫")]
    from app.turn2 import with_marks
    h = with_marks(eng, ctx)
    assert h[0]["content"] is None and h[1]["content"] == "{}"      # not on the call, not on the tool result
    assert h[2]["content"] == "⟪pause 3 h · 09:00⟫\nготово"
    assert all("ts" not in m for m in h)


def test_his_media_placeholder_without_media_column_is_his_message(tmp_path, monkeypatch):
    """History imported on joining a chat writes `[photo]` with no media column; with a sender it is his message,
    while an engine event in brackets is nobody's."""
    f = _who_started(tmp_path, monkeypatch, [("in", 0, "[photo]", {}), ("out", 5, "о", {})])
    assert f["first_today"] == "them"
    f = _who_started(tmp_path / "e", monkeypatch, [("in", 0, "[Событие: он вернулся]", {}), ("out", 5, "о", {})])
    assert f["first_today"] == "you"


# --- one implementation of the clock, one place for the docs ---------------------------------------------------------
def test_clock_helpers_have_one_implementation():
    from app import timeutil
    from core.life import state as S
    ts = ts_of("2026-03-11T23:59:00+00:00")
    for tz in ("Europe/Warsaw", "Pacific/Auckland", "America/New_York"):
        assert S.hm(tz, ts) == timeutil.hm(tz, ts)
        assert S.weekday(tz, ts) == timeutil.weekday(tz, ts)
    src = (ROOT / "core" / "chat" / "timeline.py").read_text()
    assert "ZoneInfo" not in src and "strftime" not in src


def test_architecture_names_the_pause_marks_report_key():
    assert 'ctx.report["pause_marks"]' in (ROOT / "docs" / "architecture.md").read_text()


def test_a_pause_before_the_session_started_is_not_marked(tmp_path):
    from core.chat import timeline
    eng, _ = make(tmp_path)
    now = time.time()
    add(eng, PRIVATE, "in", now - 20000, "старое", USER)
    eng.db.session(PRIVATE)                                          # the session starts now (as after /new)
    add(eng, PRIVATE, "in", now - 10, "после", USER)
    assert timeline.pause_marks(ctx_for(eng)) == []


# --- review 2 -------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("fn", ["at", "hm", "weekday"])
def test_zero_and_none_timestamps_both_mean_now(monkeypatch, fn):
    """The old behaviour of state.hm / weekday: a falsy ts (0 or None) is "now", not 1970."""
    from app import timeutil
    from core.life import state as S
    monkeypatch.setattr("app.timeutil.clock", lambda: ts_of("2026-03-11T10:00:00+00:00"))
    tz = "Europe/Warsaw"
    f = getattr(timeutil, fn)
    assert f(tz, 0) == f(tz, None) == f(tz)
    if fn != "at":
        assert getattr(S, fn)(tz, 0) == getattr(S, fn)(tz, None) == f(tz, None)
    assert f(tz, None).year == 2026 if fn == "at" else True


def test_group_marks_do_not_depend_on_who_is_writing(tmp_path, monkeypatch):
    """Marks use the whole chat; "who started" in a group stays per person (spec)."""
    from core.chat import timeline
    eng, _ = make(tmp_path, extra={"owner": {"tz": "Europe/Warsaw"}})
    chat = -2001
    t0 = ts_of("2026-03-11T08:00:00+01:00")
    monkeypatch.setattr("app.timeutil.clock", lambda: t0 + 8 * 3600)
    add(eng, chat, "in", t0, "a", USER)
    add(eng, chat, "in", t0 + 40 * 60, "b", OTHER)            # the chat went on with the other author
    add(eng, chat, "in", t0 + 80 * 60, "c", USER)             # 40 min after the other one: a pause by the whole chat
    add(eng, chat, "in", t0 + 400 * 60, "d", OTHER)           # 320 min later
    eng.db.session(chat)
    eng.db.conn.execute("UPDATE sessions SET started=0 WHERE chat_id=?", (chat,))
    by_user = timeline.pause_marks(ctx_for(eng, chat, USER))
    assert by_user == timeline.pause_marks(ctx_for(eng, chat, OTHER)) == timeline.pause_marks(ctx_for(eng, chat, None))
    assert [m[0] for m in by_user] == [t0 + 40 * 60, t0 + 80 * 60, t0 + 400 * 60]
    # no pause where the chat went on with the other one: 10 minutes after the other author's message, none
    add(eng, chat, "in", t0 + 410 * 60, "e", USER)
    assert len(timeline.pause_marks(ctx_for(eng, chat, USER))) == 3
    # while "who wrote first after the gap" stays per person
    assert timeline.facts(ctx_for(eng, chat, USER))["first_after_gap"]["who"] == "them"


def _history(eng, rows, chat=PRIVATE):
    eng.db.session(chat)
    sid = eng.db.session(chat)
    eng.db.conn.execute("UPDATE sessions SET started=0 WHERE chat_id=?", (chat,))
    for at, role, text in rows:
        eng.db.conn.execute("INSERT INTO history(chat_id, session, msg, ts) VALUES (?,?,?,?)",
                            (chat, sid, json.dumps({"role": role, "content": text}), at))


def test_a_long_running_turn_pins_the_mark_to_its_rows_known_limit(tmp_path):
    """Known limit (§7): a history row is written at the END of a turn. If a turn was still running when the message
    after a pause arrived, its rows are not earlier than that message, so the mark stands before them."""
    from app.turn2 import with_marks
    eng, _ = make(tmp_path)
    ctx = ctx_for(eng)
    _history(eng, [(1000.0, "user", "медленный"), (1000.0, "assistant", "ответ"), (2000.0, "user", "после паузы")])
    ctx.report["pause_marks"] = [(900.0, "⟪pause 3 h · 09:00⟫")]       # the message came at 900, while turn 1 was running
    h = with_marks(eng, ctx)
    assert h[0]["content"].startswith("⟪pause 3 h")                   # on the running turn's first row, not on the third


def test_a_batch_in_one_history_row_gets_one_mark(tmp_path):
    from app.turn2 import with_marks
    eng, _ = make(tmp_path)
    ctx = ctx_for(eng)
    _history(eng, [(100.0, "user", "#1 раз"), (100.0, "assistant", "ага"), (9000.0, "user", "#2 два\n#3 три\n#4 четыре"),
                   (9000.0, "assistant", "ок")])
    ctx.report["pause_marks"] = [(8000.0, "⟪pause 2 h · 10:00⟫"), (8010.0, "⟪pause 1 h · 10:10⟫")]   # two pauses, one row
    h = with_marks(eng, ctx)
    assert [m["content"].count("⟪") for m in h] == [0, 0, 2, 0]
    assert h[2]["content"].endswith("#2 два\n#3 три\n#4 четыре") and h[3]["content"] == "ок"


def test_window_cut_never_shows_a_mark_of_a_dropped_row_and_does_not_shift_it(tmp_path):
    from app.turn2 import say_history
    eng, _ = make(tmp_path, extra={"chat": {"v2SayHistory": 2}})
    ctx = ctx_for(eng)
    _history(eng, [(100.0, "user", "a"), (100.0, "assistant", "b"), (9000.0, "user", "c"), (9000.0, "assistant", "d")])
    ctx.report["pause_marks"] = [(8000.0, "⟪pause 2 h · 10:00⟫")]       # on row "c"
    h = say_history(eng, ctx)                                          # window of 2 starts at "c"
    assert [m["content"].split("\n")[-1] for m in h] == ["c", "d"] and "⟪" in h[0]["content"]
    _history(eng, [(100.0, "user", "a"), (100.0, "assistant", "b"), (9000.0, "user", "c"), (9000.0, "assistant", "d"),
                   (9100.0, "user", "e"), (9100.0, "assistant", "f")], chat=PRIVATE + 1)
    ctx2 = ctx_for(eng, PRIVATE + 1)
    ctx2.report["pause_marks"] = [(8000.0, "⟪pause 2 h · 10:00⟫")]     # the marked row "c" is outside the window of 2
    h = say_history(eng, ctx2)
    assert [m["content"] for m in h] == ["e", "f"]                      # no mark moved onto "e"


# --- a retelling is nobody's start (relay) ----------------------------------------------------------------------------
import inspect  # noqa: E402

from app.llm.base import ToolCall  # noqa: E402
from tests.test_skills import OWNER  # noqa: E402


def relay_of(eng, chat=OWNER):
    return [(r["direction"], r["relay"]) for r in eng.db.conn.execute(
        "SELECT direction, relay FROM messages WHERE chat_id=? ORDER BY id", (chat,))]


async def test_service_turn_with_relay_writes_relay_and_is_nobodys_start(tmp_path):
    eng, ch = make(tmp_path, [ChatResult("вот сводка", [], "x:y")])
    await eng.service_turn(OWNER, "перескажи сводку", relay=True)
    assert relay_of(eng) == [("out", 1)]
    f = facts_of(eng, ctx_for(eng, OWNER, OWNER))
    assert f["first_today"] is None and f["since_last_min"] is None and f["first_after_gap"] is None


async def test_service_turn_without_relay_is_her_start(tmp_path):
    """The way reach_out / proactive go: her own initiative."""
    eng, ch = make(tmp_path, [ChatResult("ты где", [], "x:y")])
    await eng.service_turn(OWNER, "напиши первой")
    assert relay_of(eng) == [("out", 0)]
    assert facts_of(eng, ctx_for(eng, OWNER, OWNER))["first_today"] == "you"


async def test_ctx_say_passes_relay_and_by_default_nothing(tmp_path):
    assert "relay" in inspect.signature(Ctx.say).parameters
    eng, ch = make(tmp_path, [ChatResult("а", [], "x:y"), ChatResult("б", [], "x:y")])
    await ctx_for(eng, OWNER, OWNER).say("пересказ", relay=True)
    await ctx_for(eng, OWNER, OWNER).say("инициатива")
    assert relay_of(eng) == [("out", 1), ("out", 0)]


async def test_tool_inside_a_relay_turn_is_relay_too(tmp_path):
    eng, ch = make(tmp_path, [ChatResult("", [ToolCall("1", "sticker_send", {"about": "кот"})], "x:y"),
                              ChatResult("глянь", [], "x:y")])
    eng.db.set("stickers", {"packs": {"p": {"title": "p", "stickers": [{"emoji": "😺", "desc": "добрый кот"}]}}})
    await eng.service_turn(OWNER, "перескажи", relay=True)
    rows = relay_of(eng)
    assert len(rows) == 2 and all(r == ("out", 1) for r in rows)


async def test_redo_inside_a_relay_turn_is_relay_too(tmp_path):
    eng, ch = make(tmp_path, [ChatResult("<function_calls>x</function_calls>", [], "x:y"), ChatResult("вот сводка", [], "x:y")])
    await eng.service_turn(OWNER, "перескажи", relay=True)
    assert [t for _, t in ch.sent] == ["вот сводка"] and relay_of(eng) == [("out", 1)]


def test_a_relay_row_inside_a_pause_leaves_mark_and_fact_line_agreeing(tmp_path, monkeypatch):
    from core.chat import timeline
    eng, _ = make(tmp_path, extra={"owner": {"tz": "Europe/Warsaw"}})
    t0 = ts_of("2026-03-11T08:00:00+01:00")
    add(eng, PRIVATE, "in", t0, "a", USER)
    add(eng, PRIVATE, "out", t0, "b")
    add(eng, PRIVATE, "out", t0 + 2 * 3600, "сводка", relay=True)           # a digest in the middle of the silence
    add(eng, PRIVATE, "in", t0 + 3 * 3600, "вернулся", USER)
    monkeypatch.setattr("app.timeutil.clock", lambda: t0 + 3 * 3600 + 60)
    eng.db.session(PRIVATE)
    eng.db.conn.execute("UPDATE sessions SET started=0 WHERE chat_id=?", (PRIVATE,))
    ctx = ctx_for(eng)
    f = facts_of(eng, ctx)
    marks = timeline.pause_marks(ctx)
    assert f["first_after_gap"] == {"who": "them", "pause_min": 180} and f["first_today"] == "them"
    assert marks == [(t0 + 3 * 3600, "⟪pause 3 h · 11:00⟫")]                   # the pause is whole


def test_add_message_writes_relay_only_for_out(tmp_path):
    eng, _ = make(tmp_path)
    eng.db.add_message(PRIVATE, "in", "x", sender_id=USER, relay=True)
    eng.db.add_message(PRIVATE, "out", "y", relay=True)
    eng.db.add_message(PRIVATE, "out", "z")
    assert [r["relay"] for r in eng.db.conn.execute("SELECT relay FROM messages ORDER BY id")] == [0, 1, 0]


def test_migration_3_adds_relay_and_the_old_code_still_opens_and_writes(tmp_path, monkeypatch):
    import app.db as D
    assert len(D.MIGRATIONS) >= 3 and "relay" in D.MIGRATIONS[2]
    path = tmp_path / "m.db"
    db = D.DB(path)
    db.add_message(1, "out", "новое", relay=True)
    assert db.conn.execute("PRAGMA user_version").fetchone()[0] == len(D.MIGRATIONS)
    db.close()
    monkeypatch.setattr(D, "MIGRATIONS", D.MIGRATIONS[:2])                 # the previous build: two migrations
    old = D.DB(path)                                                       # opens a base already at version 3
    old.conn.execute("INSERT INTO messages(chat_id, tg_id, direction, sender_id, text, media, reply_to, ts) "
                     "VALUES (?,?,?,?,?,?,?,?)", (1, None, "out", None, "старое", None, None, time.time() + 5))   # its own INSERT
    assert [(r["text"], r["relay"]) for r in old.conn.execute("SELECT * FROM messages ORDER BY id")] == [("новое", 1), ("старое", 0)]
    assert old.recent_messages(1)[-1]["text"] == "старое"
    old.close()


def out_write_problems(root: Path) -> list[str]:
    """Every add_message(...) of her outgoing in app/ and core/ of `root`: the direction is a string literal and an "out"
    call passes relay=ctx.relay itself (not False, not a variable). Returns the problems as `file:line why`."""
    out = []
    for top in ("app", "core"):
        for p in sorted((root / top).rglob("*.py")):
            for n in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
                if not (isinstance(n, ast.Call) and getattr(n.func, "attr", "") == "add_message" and len(n.args) > 1):
                    continue
                where = f"{p.relative_to(root)}:{n.lineno}"
                d = n.args[1]
                if not (isinstance(d, ast.Constant) and isinstance(d.value, str)):
                    out.append(f"{where} direction is not a string literal")
                elif d.value == "out":
                    r = next((k.value for k in n.keywords if k.arg == "relay"), None)
                    if not (isinstance(r, ast.Attribute) and r.attr == "relay" and isinstance(r.value, ast.Name)
                            and r.value.id == "ctx"):
                        out.append(f"{where} relay is not ctx.relay")
    return out


def _plant(tmp_path, call: str) -> Path:
    (tmp_path / "core").mkdir(parents=True)
    (tmp_path / "app").mkdir()
    (tmp_path / "core" / "x.py").write_text(f"def f(ctx, direction):\n    {call}\n")
    return tmp_path


def test_every_out_message_write_passes_ctx_relay():
    """Completeness: each add_message(..., "out", ...) in app/ and core/ passes relay=ctx.relay (no ContextVar)."""
    assert out_write_problems(ROOT) == []
    n = sum(1 for top in ("app", "core") for p in (ROOT / top).rglob("*.py") for c in ast.walk(ast.parse(p.read_text(encoding="utf-8")))
            if isinstance(c, ast.Call) and getattr(c.func, "attr", "") == "add_message" and len(c.args) > 1
            and isinstance(c.args[1], ast.Constant) and c.args[1].value == "out")
    assert n == 8                                                          # the eight places of her outgoing


def test_completeness_test_catches_a_planted_wrong_write(tmp_path):
    ok = 'ctx.db.add_message(1, "out", "t", relay=ctx.relay)'
    assert out_write_problems(_plant(tmp_path / "a", ok)) == []
    assert out_write_problems(_plant(tmp_path / "b", 'ctx.db.add_message(1, "out", "t", relay=False)'))
    assert out_write_problems(_plant(tmp_path / "c", 'ctx.db.add_message(1, "out", "t")'))
    assert out_write_problems(_plant(tmp_path / "d", 'ctx.db.add_message(1, direction, "t", relay=ctx.relay)'))
    assert out_write_problems(_plant(tmp_path / "e", 'ctx.db.add_message(1, "out", "t", relay=other.relay)'))


def say_relay_by_function(path: Path) -> dict[str, bool]:
    """{name of the function that calls `.say(`: relay=True is passed} in a file."""
    out = {}
    for fn in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for n in ast.walk(fn):
                if isinstance(n, ast.Call) and getattr(n.func, "attr", "") == "say":
                    r = next((k.value for k in n.keywords if k.arg == "relay"), None)
                    out[fn.name] = isinstance(r, ast.Constant) and r.value is True
    return out


def test_only_the_joined_chat_summary_is_a_relay_in_core():
    """guests.py: tell_owner_about_join retells others' words (relay); snitch is her impression of a person (not)."""
    got = say_relay_by_function(ROOT / "core" / "people" / "guests.py")
    assert got.get("tell_owner_about_join") is True and got.get("snitch") is False
    assert [f for f, r in got.items() if r] == ["tell_owner_about_join"]


def test_media_placeholder_kinds_come_from_one_list_that_covers_the_channels():
    from app.channels.base import MEDIA_KINDS
    from core.chat import timeline
    for kind in MEDIA_KINDS:
        assert timeline.MEDIA_PLACEHOLDER.fullmatch(f"[{kind}]")
    made = set()
    for p in (ROOT / "app" / "channels").glob("*.py"):
        for n in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
            if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "Media" and n.args:
                if isinstance(n.args[0], ast.Constant):
                    made.add(n.args[0].value)
            if isinstance(n, ast.Constant) and n.value in ("voice", "video_note", "video"):
                made.add(n.value)
    assert made and made <= set(MEDIA_KINDS), made - set(MEDIA_KINDS)


# --- step 3, device A: numbered lines F0/F1/F2 (docs/architecture.md §7) --------------------------------------------------
def lines_of(ctx):
    from core.chat import timeline
    return dict(timeline.lines(timeline.facts(ctx)))


def batch_ctx(eng, at, text="x", chat=PRIVATE, user=USER, mid=900):
    """A context whose current batch is one message of his, already written to `messages` as the engine does it."""
    from app.channels.base import Incoming
    add(eng, chat, "in", at, text, user, tg_id=mid)
    if chat > 0:
        owners(eng, chat)
    return Ctx(eng, chat, "owner", user, [Incoming(chat_id=chat, sender_id=user, text=text, msg_id=mid, ts=at)])


def at_clock(monkeypatch, iso):
    monkeypatch.setattr("app.timeutil.clock", lambda: ts_of(iso))


def new_eng(tmp_path, tz="Europe/Warsaw"):
    eng, _ = make(tmp_path, extra={"owner": {"tz": tz}})
    return eng


F0 = "F0: since the last message in this chat: {}"
F1 = "F1: today's first message (before this one) — {}"
F2 = "F2: after the last pause of {} the chat was resumed by {} at {}"
EXPECTED_LINES = {
    "01_night_midnight": (F0.format("15 min"), F1.format("yours, 00:05"), F2.format("1 h 28 min", "them", "23:30")),
    "02_he_first_in_the_morning": (F0.format("15 min"), F1.format("theirs, 08:50"), F2.format("10 h 50 min", "them", "08:50")),
    "03_she_first_after_a_pause": (F0.format("10 min"), F1.format("theirs, 12:00"), F2.format("2 h 55 min", "you", "15:00")),
    "05_time_zones": (F0.format("10 min"), F1.format("theirs, 00:30"), F2.format("1 h", "them", "00:30")),   # his day is Auckland's
    "08_only_hers": (F0.format("5 min"), F1.format("yours, 08:00"), F2.format("5 h 50 min", "you", "14:00")),
}


@pytest.mark.parametrize("name", sorted(EXPECTED_LINES))
def test_lines_on_a_story(tmp_path, monkeypatch, name):
    s, eng, ctx = load_story(tmp_path, next(p for p in STORIES if p.stem == name), monkeypatch)
    assert lines_of(ctx) == dict(zip(("F0", "F1", "F2"), EXPECTED_LINES[name]))


def test_empty_chat_has_only_f0_and_no_earlier_messages(tmp_path, monkeypatch):
    s, eng, ctx = load_story(tmp_path, next(p for p in STORIES if p.stem.startswith("07_")), monkeypatch)
    assert list(lines_of(ctx)) == ["F0"] and "no earlier messages" in lines_of(ctx)["F0"]


def test_group_gets_only_f0(tmp_path, monkeypatch):
    """F1/F2 are per person and the marks are over the whole chat: in a group the persona sees F0 only."""
    from core.chat import timeline
    s, eng, ctx = load_story(tmp_path, next(p for p in STORIES if p.stem.startswith("06_")), monkeypatch)
    f = timeline.facts(ctx)
    assert f["first_today"] == "you" and f["first_after_gap"]["pause_min"] == 53          # facts() itself is unchanged
    assert list(lines_of(ctx)) == ["F0"] and lines_of(ctx)["F0"] == F0.format("5 min")
    assert "F1" not in timeline.line(f) and "F2" not in timeline.line(f)


def test_line_is_the_numbered_lines_joined(tmp_path, monkeypatch):
    from core.chat import timeline
    s, eng, ctx = load_story(tmp_path, next(p for p in STORIES if p.stem.startswith("03_")), monkeypatch)
    f = timeline.facts(ctx)
    got = timeline.lines(f)
    assert [n for n, _ in got] == ["F0", "F1", "F2"] and all(text.startswith(n + ": ") for n, text in got)
    assert timeline.line(f) == "; ".join(text for _, text in got)


def test_resuming_with_the_current_message_is_not_the_previous_resumption(tmp_path, monkeypatch):
    """Cause 1: the batch is already in `messages`; F1/F2 count rows before it, F2 says 'this message'."""
    from core.chat import timeline
    eng = new_eng(tmp_path)
    for hm, d in (("09:10", "in"), ("09:12", "out"), ("12:00", "in"), ("12:05", "out")):
        add(eng, PRIVATE, d, ts_of(f"2026-03-11T{hm}:00+01:00"), "x", USER)
    ctx = batch_ctx(eng, ts_of("2026-03-11T18:00:00+01:00"))
    at_clock(monkeypatch, "2026-03-11T18:00:30+01:00")
    f = timeline.facts(ctx)
    assert f["first_after_gap"] == {"who": "them", "pause_min": 168}                    # the resumption at 12:00, not this one
    assert lines_of(ctx) == {"F0": F0.format("5 h 55 min"), "F1": F1.format("theirs, 09:10"),
                             "F2": "F2: after a pause of 5 h 55 min the chat was resumed by them with this message"}


def test_without_a_pause_before_the_batch_f2_is_the_last_resumption(tmp_path, monkeypatch):
    eng = new_eng(tmp_path)
    for hm, d in (("09:10", "in"), ("09:12", "out"), ("12:00", "in"), ("12:05", "out")):
        add(eng, PRIVATE, d, ts_of(f"2026-03-11T{hm}:00+01:00"), "x", USER)
    ctx = batch_ctx(eng, ts_of("2026-03-11T12:10:00+01:00"))
    at_clock(monkeypatch, "2026-03-11T12:10:30+01:00")
    assert lines_of(ctx)["F2"] == F2.format("2 h 48 min", "them", "12:00")


def test_first_message_of_the_day_is_this_message_and_has_no_f1(tmp_path, monkeypatch):
    eng = new_eng(tmp_path)
    for hm, d in (("22:00", "in"), ("22:05", "out")):
        add(eng, PRIVATE, d, ts_of(f"2026-03-10T{hm}:00+01:00"), "x", USER)
    ctx = batch_ctx(eng, ts_of("2026-03-11T09:00:00+01:00"))
    at_clock(monkeypatch, "2026-03-11T09:00:30+01:00")
    got = lines_of(ctx)
    assert "F1" not in got
    assert got["F2"] == "F2: after a pause of 10 h 55 min the chat was resumed by them with this message"


def test_f2_is_the_last_16_hours_through_midnight(tmp_path, monkeypatch):
    eng = new_eng(tmp_path)
    for hm, d in (("20:00", "in"), ("20:05", "out"), ("23:40", "in")):
        add(eng, PRIVATE, d, ts_of(f"2026-03-10T{hm}:00+01:00"), "x", USER)
    ctx = ctx_for(eng)
    at_clock(monkeypatch, "2026-03-11T00:10:00+01:00")                   # the day changed after the return
    got = lines_of(ctx)
    assert got["F2"] == F2.format("3 h 35 min", "them", "23:40") and "F1" not in got   # F1 by his calendar: 00:10 is a new day
    at_clock(monkeypatch, "2026-03-11T15:30:00+01:00")                   # 15 h 50 min after the return: still in
    assert "F2" in lines_of(ctx)
    at_clock(monkeypatch, "2026-03-11T16:00:00+01:00")                   # 16 h 20 min: gone
    assert "F2" not in lines_of(ctx)


def test_f2_is_counted_from_the_batch_not_from_the_clock(tmp_path, monkeypatch):
    """With a batch the window is measured from its first message (a turn can run late)."""
    eng = new_eng(tmp_path)
    for hm, d in (("08:00", "in"), ("08:05", "out"), ("10:00", "in"), ("10:05", "out")):
        add(eng, PRIVATE, d, ts_of(f"2026-03-11T{hm}:00+01:00"), "x", USER)
    ctx = batch_ctx(eng, ts_of("2026-03-11T10:10:00+01:00"))
    at_clock(monkeypatch, "2026-03-12T10:00:00+01:00")                   # the clock is a day later
    assert lines_of(ctx)["F2"] == F2.format("1 h 55 min", "them", "10:00")


def test_one_rounding_for_marks_f2_and_f0(tmp_path, monkeypatch):
    """89.5 minutes is '1 h 29 min' in the mark, in F2 and in F0 — one `// 60`, never `round()`."""
    from core.chat import timeline
    eng = new_eng(tmp_path)
    t0 = ts_of("2026-03-11T08:00:00+01:00")
    add(eng, PRIVATE, "in", t0, "x", USER)
    add(eng, PRIVATE, "in", t0 + 5370, "y", USER)                       # 89.5 minutes later
    eng.db.session(PRIVATE)
    eng.db.conn.execute("UPDATE sessions SET started=0 WHERE chat_id=?", (PRIVATE,))
    ctx = ctx_for(eng)
    at_clock(monkeypatch, "2026-03-11T11:00:00+01:00")
    assert timeline.facts(ctx)["first_after_gap"]["pause_min"] == 89
    assert timeline.pause_marks(ctx)[-1][1] == "⟪pause 1 h 29 min · 09:29⟫"
    assert lines_of(ctx)["F2"] == F2.format("1 h 29 min", "them", "09:29")
    at_clock(monkeypatch, "2026-03-11T10:59:00+01:00")                  # 89.5 minutes after the last message
    assert lines_of(ctx)["F0"] == F0.format("1 h 29 min")


def _time_of(text):
    m = re.search(r"(\d+ d(?: \d+ h)?|\d+ h(?: \d+ min)?|\d+ min)(?: · | the chat was resumed by \w+ at )(\d\d:\d\d)", text)
    return m.groups()


def test_the_mark_in_the_history_is_the_f2_before_the_batch(tmp_path, monkeypatch):
    from core.chat import timeline
    eng = new_eng(tmp_path)
    t0 = ts_of("2026-03-11T08:00:00+01:00")
    add(eng, PRIVATE, "in", t0, "x", USER)
    add(eng, PRIVATE, "out", t0 + 300, "y")
    add(eng, PRIVATE, "in", t0 + 300 + 187 * 60, "z", USER)             # he returns after 3 h 7 min
    eng.db.session(PRIVATE)
    eng.db.conn.execute("UPDATE sessions SET started=0 WHERE chat_id=?", (PRIVATE,))
    ctx = ctx_for(eng)
    at_clock(monkeypatch, "2026-03-11T12:00:00+01:00")
    assert _time_of(timeline.pause_marks(ctx)[-1][1]) == _time_of(lines_of(ctx)["F2"]) == ("3 h 7 min", "11:12")


def test_the_mark_before_the_batch_is_the_this_message_pause(tmp_path, monkeypatch):
    from core.chat import timeline
    eng = new_eng(tmp_path)
    t0 = ts_of("2026-03-11T08:00:00+01:00")
    add(eng, PRIVATE, "in", t0, "x", USER)
    add(eng, PRIVATE, "out", t0 + 300, "y")
    ctx = batch_ctx(eng, t0 + 300 + 187 * 60)
    eng.db.session(PRIVATE)
    eng.db.conn.execute("UPDATE sessions SET started=0 WHERE chat_id=?", (PRIVATE,))
    at_clock(monkeypatch, "2026-03-11T11:13:00+01:00")
    assert timeline.pause_marks(ctx)[-1][1].startswith("⟪pause 3 h 7 min · ")
    assert lines_of(ctx)["F2"] == "F2: after a pause of 3 h 7 min the chat was resumed by them with this message"


def test_after_new_there_is_no_mark_and_f2_stays(tmp_path, monkeypatch):
    from core.chat import timeline
    path = next(p for p in STORIES if p.stem.startswith("03_"))
    s, eng, ctx = load_story(tmp_path, path, monkeypatch)
    eng.db.session(PRIVATE)
    eng.db.conn.execute("UPDATE sessions SET started=0 WHERE chat_id=?", (PRIVATE,))
    assert timeline.pause_marks(ctx) != []
    before = lines_of(ctx)
    eng.db.new_session(PRIVATE)
    assert timeline.pause_marks(ctx) == []                              # the new session starts without the old pause
    assert lines_of(ctx) == before and "F2" in before                   # the facts follow `messages`, as written in §7


def test_time_facts_puts_the_lines_in_the_report_and_returns_clock_and_f0(tmp_path, monkeypatch):
    from core.chat import timeline
    s, eng, ctx = load_story(tmp_path, next(p for p in STORIES if p.stem.startswith("03_")), monkeypatch)
    ctx.report["v2"] = True
    note = timeline.time_facts(ctx, "")
    assert [n for n, _ in ctx.report["time_lines"]] == ["F0", "F1", "F2"]
    assert note.startswith("[Time: for them ") and note.endswith(".]")
    assert F0.format("10 min") in note and "F1:" not in note and "F2:" not in note
    ctx2 = ctx_for(eng)                                                 # v1: no note, no lines
    assert timeline.time_facts(ctx2, "") is None and "time_lines" not in ctx2.report


def test_time_fact_lines_start_with_the_heads_the_leak_cut_knows():
    """Каждая строка lines() начинается с «F<n>: » и одного из начал TIME_FACT_HEADS[n] — по ним drop_meta узнаёт повтор."""
    from app.text import TIME_FACT_HEADS
    from core.chat.timeline import lines
    base = {"since_last_min": 9, "group": False, "first_today": "you", "tz": "UTC", "first_today_ts": 0,
            "resumed_now_min": None, "first_after_gap": {"who": "them", "pause_min": 300}, "resumed_ts": 0}
    for f in (base, {**base, "since_last_min": None, "resumed_now_min": 120}):
        for num, text in lines(f):
            assert any(text.startswith(f"{num}: {h}") for h in TIME_FACT_HEADS[num]), text



# A day longer than the read window (live 23.12: 622 messages in the owner's chat, the window was 400): the facts must name
# the real first message of the day and the real last resumption, not the first one left in the window.
LONG_DAY_NOW = ts_of("2026-12-23T18:00:00+01:00")


def _long_day(tmp_path, monkeypatch, n=500):
    eng, _ = make(tmp_path, extra={"owner": {"tz": "Europe/Warsaw"}, "persona": {"tz": "Europe/Warsaw"}})
    add(eng, PRIVATE, "out", ts_of("2026-12-22T23:50:00+01:00"), "спокойной", None)        # yesterday, hers
    add(eng, PRIVATE, "in", ts_of("2026-12-23T00:14:00+01:00"), "не сплю", USER)           # today's first: his
    t = ts_of("2026-12-23T00:15:00+01:00")
    for i in range(n):                                                                          # 00:15–… one a minute, no pause
        add(eng, PRIVATE, "out" if i % 2 else "in", t + i * 60, f"m{i}", USER)
    resumed = ts_of("2026-12-23T10:00:00+01:00")                                               # pause, then she resumes
    add(eng, PRIVATE, "out", resumed, "я тут", None)
    for i in range(n):
        add(eng, PRIVATE, "in" if i % 2 else "out", resumed + 30 + i * 30, f"k{i}", USER)
    monkeypatch.setattr("app.timeutil.clock", lambda: LONG_DAY_NOW)
    return facts_of(eng, ctx_for(eng)), resumed


def test_first_today_in_a_day_longer_than_the_window_is_the_real_first(tmp_path, monkeypatch):
    f, _ = _long_day(tmp_path, monkeypatch)
    assert (f["first_today"], f["first_today_ts"]) == ("them", ts_of("2026-12-23T00:14:00+01:00"))


def test_last_resumption_in_a_day_longer_than_the_window_is_found(tmp_path, monkeypatch):
    f, resumed = _long_day(tmp_path, monkeypatch)
    assert f["resumed_ts"] == resumed and f["first_after_gap"]["who"] == "you"


def test_first_today_is_by_his_local_midnight_not_utc(tmp_path, monkeypatch):
    """00:14 in Warsaw is 23:14 UTC of the day before: still today's first by his clock; 23:50 of yesterday is not."""
    f, _ = _long_day(tmp_path, monkeypatch, n=3)
    assert (f["first_today"], f["first_today_ts"]) == ("them", ts_of("2026-12-23T00:14:00+01:00"))


def test_exactly_400_messages_today_first_is_the_real_first(tmp_path, monkeypatch):
    eng, _ = make(tmp_path, extra={"owner": {"tz": "Europe/Warsaw"}})
    t = ts_of("2026-12-23T08:00:00+01:00")
    for i in range(400):
        add(eng, PRIVATE, "out" if i % 2 == 0 else "in", t + i * 60, f"m{i}", USER)
    monkeypatch.setattr("app.timeutil.clock", lambda: LONG_DAY_NOW)
    f = facts_of(eng, ctx_for(eng))
    assert (f["first_today"], f["first_today_ts"]) == ("you", t)


def test_long_day_where_she_wrote_first(tmp_path, monkeypatch):
    eng, _ = make(tmp_path, extra={"owner": {"tz": "Europe/Warsaw"}})
    t = ts_of("2026-12-23T07:30:00+01:00")
    for i in range(600):
        add(eng, PRIVATE, "out" if i % 2 == 0 else "in", t + i * 60, f"m{i}", USER)
    monkeypatch.setattr("app.timeutil.clock", lambda: LONG_DAY_NOW)
    f = facts_of(eng, ctx_for(eng))
    assert (f["first_today"], f["first_today_ts"]) == ("you", t)


def test_first_turn_of_the_day_has_no_first_today(tmp_path, monkeypatch):
    """Yesterday's chat, today only his message being answered now: nobody wrote before it today — no F1."""
    eng, _ = make(tmp_path, extra={"owner": {"tz": "Europe/Warsaw"}})
    add(eng, PRIVATE, "out", ts_of("2026-12-22T23:40:00+01:00"), "спокойной", None)
    now = ts_of("2026-12-23T09:00:00+01:00")
    add(eng, PRIVATE, "in", now, "доброе", USER, tg_id=77)
    monkeypatch.setattr("app.timeutil.clock", lambda: now)
    ctx = Ctx(eng, owners(eng), "owner", USER, [msg(PRIVATE, "доброе", mid=77, ts=now)])
    f = facts_of(eng, ctx)
    assert f["first_today"] is None and f["since_last_min"] is not None


def test_empty_chat_has_no_facts_and_does_not_fail(tmp_path, monkeypatch):
    eng, _ = make(tmp_path, extra={"owner": {"tz": "Europe/Warsaw"}})
    monkeypatch.setattr("app.timeutil.clock", lambda: LONG_DAY_NOW)
    f = facts_of(eng, ctx_for(eng))
    assert f["first_today"] is None and f["since_last_min"] is None and f["first_after_gap"] is None


def test_a_group_reads_only_the_window(tmp_path, monkeypatch):
    """A group shows F0 only (lines), so its facts do not read the whole day: no extra cost on a busy group."""
    from core.chat import timeline
    seen = []
    real = timeline._rows
    monkeypatch.setattr(timeline, "_rows", lambda ctx, whole=False, since=None: seen.append(since) or real(ctx, whole, since))
    eng, _ = make(tmp_path, extra={"owner": {"tz": "Europe/Warsaw"}})
    monkeypatch.setattr("app.timeutil.clock", lambda: LONG_DAY_NOW)
    timeline.facts(ctx_for(eng, chat=-500, user=USER))
    timeline.facts(ctx_for(eng))
    assert seen[0] is None and seen[1] is not None


def test_morning_after_a_night_talk_names_who_woke_whom(tmp_path, monkeypatch):
    """«Who wrote first this morning?» after a night talk: F1 counts from midnight (his 00:14, the tail of the night talk);
    the morning is the first message after the night break — she, 07:22, four times before he answered. F2 names only the
    last pause (18:32 → 21:03), so after any later pause the morning is lost. The facts must carry both, so the thought can pick by the meaning of the question (no word lists in code)."""
    from core.chat import timeline
    eng, _ = make(tmp_path, extra={"owner": {"tz": "Europe/Warsaw"}})
    add(eng, PRIVATE, "in", ts_of("2026-12-22T23:50:00+01:00"), "a", USER)
    add(eng, PRIVATE, "in", ts_of("2026-12-23T00:14:00+01:00"), "b", USER)
    add(eng, PRIVATE, "out", ts_of("2026-12-23T00:20:00+01:00"), "c")
    for hm in ("07:22", "07:40", "07:55", "08:05"):
        add(eng, PRIVATE, "out", ts_of(f"2026-12-23T{hm}:00+01:00"), "d")
    add(eng, PRIVATE, "in", ts_of("2026-12-23T08:10:00+01:00"), "e", USER)
    add(eng, PRIVATE, "out", ts_of("2026-12-23T18:32:00+01:00"), "f")      # a later pause: F2 now names 21:03, not the morning
    now = ts_of("2026-12-23T21:03:00+01:00")
    add(eng, PRIVATE, "in", now, "g", USER, tg_id=90)
    monkeypatch.setattr("app.timeutil.clock", lambda: now)
    ctx = Ctx(eng, owners(eng), "owner", USER, [msg(PRIVATE, "g", mid=90, ts=now)])
    f = facts_of(eng, ctx)
    assert (f["first_today"], f["first_today_ts"]) == ("them", ts_of("2026-12-23T00:14:00+01:00"))
    other = [t for k, t in timeline.lines(f) if not t.startswith("F1")]
    assert any("07:22" in t and "you" in t and "4" in t for t in other), other


def test_morning_without_a_night_break_has_no_extra_fact(tmp_path, monkeypatch):
    """Guard for the 0.5.5 fact: a day that starts in the morning has no night break inside it — no line with 07:22
    other than F1 (passes today and must keep passing)."""
    from core.chat import timeline
    eng, _ = make(tmp_path, extra={"owner": {"tz": "Europe/Warsaw"}})
    add(eng, PRIVATE, "out", ts_of("2026-12-23T07:22:00+01:00"), "d")
    now = ts_of("2026-12-23T07:30:00+01:00")
    add(eng, PRIVATE, "in", now, "e", USER, tg_id=91)
    monkeypatch.setattr("app.timeutil.clock", lambda: now)
    f = facts_of(eng, Ctx(eng, owners(eng), "owner", USER, [msg(PRIVATE, "e", mid=91, ts=now)]))
    assert not [t for k, t in timeline.lines(f) if "07:22" in t and not t.startswith("F1")]


def test_a_day_longer_than_the_window_keeps_f1_and_f2(tmp_path, monkeypatch):
    """Edge for 6d543f8: today holds more than LOOKBACK messages; the first is his 00:05, then a pause and a resumption.
    F1 must see the 00:05 (outside the last-LOOKBACK window), F2 — who resumed."""
    from core.chat import timeline
    eng, _ = make(tmp_path, extra={"owner": {"tz": "Europe/Warsaw"}})
    add(eng, PRIVATE, "in", ts_of("2026-12-23T00:05:00+01:00"), "a", USER)
    add(eng, PRIVATE, "out", ts_of("2026-12-23T00:10:00+01:00"), "b")
    base = ts_of("2026-12-23T09:00:00+01:00")
    for i in range(timeline.LOOKBACK + 20):
        add(eng, PRIVATE, "out" if i % 2 else "in", base + i * 60, "m", USER)
    now = base + (timeline.LOOKBACK + 40) * 60
    add(eng, PRIVATE, "in", now, "q", USER, tg_id=95)
    monkeypatch.setattr("app.timeutil.clock", lambda: now)
    f = facts_of(eng, Ctx(eng, owners(eng), "owner", USER, [msg(PRIVATE, "q", mid=95, ts=now)]))
    assert (f["first_today"], f["first_today_ts"]) == ("them", ts_of("2026-12-23T00:05:00+01:00"))
    assert f["first_after_gap"] == {"who": "them", "pause_min": 530} and f["resumed_ts"] == base


def test_a_daytime_break_is_not_the_night_break(tmp_path, monkeypatch):
    """F3 only for a break that began before chat.timeline.nightEndH: 09:15 → 18:40 is a daytime break, no F3 line."""
    from core.chat import timeline
    eng, _ = make(tmp_path, extra={"owner": {"tz": "Europe/Warsaw"}})
    add(eng, PRIVATE, "out", ts_of("2026-12-23T09:10:00+01:00"), "a")
    add(eng, PRIVATE, "in", ts_of("2026-12-23T09:15:00+01:00"), "b", USER)
    add(eng, PRIVATE, "in", ts_of("2026-12-23T18:40:00+01:00"), "c", USER)
    now = ts_of("2026-12-23T18:50:00+01:00")
    add(eng, PRIVATE, "in", now, "d", USER, tg_id=96)
    monkeypatch.setattr("app.timeutil.clock", lambda: now)
    f = facts_of(eng, Ctx(eng, owners(eng), "owner", USER, [msg(PRIVATE, "d", mid=96, ts=now)]))
    assert f["night_break"] is None and not [k for k, _ in timeline.lines(f) if k == "F3"]


def test_night_break_thresholds_are_settings(tmp_path, monkeypatch):
    """chat.timeline.nightGapH / nightEndH are read from the settings: with nightEndH = 0 no break counts as the night one."""
    eng, _ = make(tmp_path, extra={"owner": {"tz": "Europe/Warsaw"}, "chat": {"timeline": {"nightEndH": 0}}})
    add(eng, PRIVATE, "in", ts_of("2026-12-23T00:14:00+01:00"), "b", USER)
    add(eng, PRIVATE, "out", ts_of("2026-12-23T07:22:00+01:00"), "d")
    now = ts_of("2026-12-23T07:30:00+01:00")
    add(eng, PRIVATE, "in", now, "e", USER, tg_id=92)
    monkeypatch.setattr("app.timeutil.clock", lambda: now)
    f = facts_of(eng, Ctx(eng, owners(eng), "owner", USER, [msg(PRIVATE, "e", mid=92, ts=now)]))
    assert f["night_break"] is None


def test_f1_after_a_night_talk_points_to_f3(tmp_path, monkeypatch):
    """With a night break F1 (from midnight) is the tail of the night talk: its line says so and points to F3 for the
    morning; without a night break F1 has no such tail."""
    from core.chat import timeline
    eng, _ = make(tmp_path, extra={"owner": {"tz": "Europe/Warsaw"}})
    add(eng, PRIVATE, "in", ts_of("2026-12-23T00:14:00+01:00"), "b", USER)
    add(eng, PRIVATE, "out", ts_of("2026-12-23T07:22:00+01:00"), "d")
    now = ts_of("2026-12-23T07:30:00+01:00")
    add(eng, PRIVATE, "in", now, "e", USER, tg_id=93)
    monkeypatch.setattr("app.timeutil.clock", lambda: now)
    f = facts_of(eng, Ctx(eng, owners(eng), "owner", USER, [msg(PRIVATE, "e", mid=93, ts=now)]))
    f1 = next(t for k, t in timeline.lines(f) if k == "F1")
    assert f1.endswith("00:14 — the tail of the night talk; the morning is F3"), f1
