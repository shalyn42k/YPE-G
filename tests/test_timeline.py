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


def ctx_for(eng, chat=PRIVATE, user=USER):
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


def test_who_started_system_summary_and_receipt_do_not_count(tmp_path, monkeypatch):
    eng, _ = make(tmp_path, extra={"owner": {"tz": "Europe/Warsaw"}})
    add(eng, PRIVATE, "in", NOW - 3600, "сводка за вчера", None)            # no person behind it
    add(eng, PRIVATE, "in", NOW - 3500, "ok", 0)
    add(eng, PRIVATE, "out", NOW - 1000, "привет")
    monkeypatch.setattr("app.timeutil.clock", lambda: NOW)
    f = facts_of(eng, ctx_for(eng))
    assert f["first_today"] == "you" and f["since_last_min"] == 16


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
    assert "since last message" in say.messages[-1]["content"]
    assert "since last message" in think.messages[0]["content"]
    assert MARK_RE.search(think.messages[0]["content"])                  # `_chat()` of the think step marks the pause too
    assert think.messages[0]["content"].count("since last message") == 1
    eng1, _ = make(tmp_path / "v1", [ChatResult("ну давай", [], "x:y")])
    put_history(eng1, PRIVATE, mark_rows(now, 180))
    await eng1.reply([msg(PRIVATE, "привет")])
    r = eng1.llm.reqs[0]
    assert "since last message" not in req_text(r) + r.system and "⟪" not in req_text(r) + r.system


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
    assert any("since last message: 15 min; today they wrote first; after the gap they wrote first" in line for line in out)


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
def test_mark_threshold_edges_follow_messages(tmp_path, minutes, marked):
    from core.chat import timeline
    eng, _ = make(tmp_path)
    t0 = ts_of("2026-03-11T08:00:00+01:00")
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


async def test_joined_history_photo_counts_as_his_message(tmp_path, monkeypatch):
    """A photo imported with the chat history is written with its media, so `[photo]` is not taken for an engine event."""
    from app.channels.base import Incoming, Media
    eng, _ = make(tmp_path, extra={"owner": {"tz": "Europe/Warsaw"}})
    chat = -2001
    await eng.on_joined(chat, "чат", "группа", [Incoming(chat, USER, "", msg_id=5, ts=NOW - 600, media=[Media("photo")])],
                        added_by=100)
    add(eng, chat, "out", NOW - 300, "о")
    monkeypatch.setattr("app.timeutil.clock", lambda: NOW)
    assert facts_of(eng, ctx_for(eng, chat, USER))["first_today"] == "them"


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
