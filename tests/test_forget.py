"""Забыть период (/забыть) и ежедневная уборка (housekeeping): отдельно от остальной гигиены памяти. Тексты — выдуманные."""
from __future__ import annotations

import json
import os
import time

from tests.test_skills import GROUP, GUEST, OPEN, OWNER, make, msg, octx

HOUR = 3600


# --- 6. забыть период ---------------------------------------------------------------------------------------

def _window(eng):
    """Окно в «позавчера»: безопасно в прошлом при любом времени прогона."""
    base = time.time() - 2 * 86400
    return base, base + 3600


def _fill(eng, s, u, tmp_path):
    """Посеять окно (s..u) и соседей вне его во всех хранилищах."""
    from app.persona import state_dir
    from core.life import state as S
    inside, outside = s + 600, u + 7200
    for ts, t in ((inside, "внутри окна"), (outside, "вне окна"), (s - 7200, "до окна")):
        eng.db.add_message(OWNER, "in", t, sender_id=OWNER, ts=ts)
        eng.db.append_history(OWNER, [{"role": "user", "content": t}])
    eng.db.conn.execute("UPDATE history SET ts=CASE WHEN id=1 THEN ? WHEN id=2 THEN ? ELSE ? END", (inside, outside, s - 7200))
    eng.db.conn.execute("INSERT INTO events(ts, kind, data) VALUES (?, 'decision', '{}')", (inside,))
    eng.db.conn.execute("INSERT INTO events(ts, kind, data) VALUES (?, 'decision', '{}')", (outside,))
    eng.db.add_summary("compaction", "сжатый кусок окна", chat_id=OWNER)
    eng.db.conn.execute("UPDATE summaries SET ts=?", (u + 60,))       # сделана после окна, пересказывает его (сообщения окна — в её чате)
    eng.db.set("journal", [{"ts": inside, "chat": OWNER, "label": "л", "text": "в окне", "private": False},
                           {"ts": outside, "chat": OWNER, "label": "л", "text": "после", "private": False}])
    eng.db.set("attitude", {"queue": {str(GROUP): inside}, "people": {"7": {"events": [
        {"ts": inside, "kind": "наезд"}, {"ts": outside, "kind": "комплимент"}]}},
        "complain": [{"id": 7, "due": inside, "told": None}, {"id": 8, "due": outside, "told": None}]})
    eng.db.set("proactive", {"day": "x", "last": inside, "sent": 2})
    eng.db.set("dayplan", {"date": "d", "items": [1], "made": inside})
    eng.db.set("scene:card", {"mode": "ролевая", "ts": inside})
    eng.db.set("scene:end", inside)
    eng.db.set("grudge", {"100": {"ep": inside, "group": True}, "101": {"ep": outside}})
    eng.db.set("sleep", {"until": inside})                                     # текущее состояние — не трогается
    tz = S.his_tz(octx(eng))
    day = S.day(tz, inside)
    mem = state_dir(eng.cfg) / "memory"
    mem.mkdir(parents=True, exist_ok=True)
    t_in, t_out = f"{S.day(tz, inside)} {S.hm(tz, inside)}", f"{S.day(tz, outside)} {S.hm(tz, outside)}"   # полное время: окно может пройти полночь
    (mem / f"день-{day}.md").write_text(f"# Day\n\n- {t_in} л: в окне\n- {t_out} л: после\n")
    (mem / f"{day}.md").write_text(f"# {day}\n- {t_in} событие окна\n- {t_out} событие после\n\n## Резюме дня\n- итог\n")
    (mem / "друзья.md").write_text(f"# Друзья\n\n## Боб · id 5\n- {day}: заметка дня\n- 2001-01-01: старая\n")
    bk = state_dir(eng.cfg) / "backups"
    (bk / "old-copy").mkdir(parents=True, exist_ok=True)
    (bk / "old-copy" / "f.md").write_text("x")
    return day, mem


def test_forget_window_leaves_no_trace(tmp_path):
    from app.persona import state_dir
    from core.core import forget
    eng, _ = make(tmp_path, extra={**OPEN, "paths": {"state": str(tmp_path / "st")}})
    s, u = _window(eng)
    day, mem = _fill(eng, s, u, tmp_path)
    c = octx(eng)
    rep = forget.forget(c, s, u)
    db = eng.db
    texts = [r["text"] for r in db.conn.execute("SELECT text FROM messages ORDER BY ts")]
    assert texts == ["до окна", "вне окна"]
    assert not db.search("внутри")                                              # и полнотекстовый индекс
    assert db.conn.execute("SELECT COUNT(*) FROM history").fetchone()[0] == 2
    assert not any("внутри" in r["msg"] for r in db.conn.execute("SELECT msg FROM history"))
    assert db.conn.execute("SELECT COUNT(*) FROM events WHERE kind='decision'").fetchone()[0] == 1
    assert db.conn.execute("SELECT COUNT(*) FROM summaries").fetchone()[0] == 0          # период выведен по сообщениям чата
    assert rep["summaries"] == 1
    assert [e["text"] for e in db.get("journal")] == ["после"]
    att = db.get("attitude")
    assert att["queue"] == {} and [e["kind"] for e in att["people"]["7"]["events"]] == ["комплимент"]
    assert [x["id"] for x in att["complain"]] == [8]
    assert "last" not in db.get("proactive") and db.get("proactive")["sent"] == 2
    assert db.get("dayplan") is None and db.get("scene:card") is None and db.get("scene:end") is None
    assert list(db.get("grudge")) == ["101"]
    assert db.get("sleep") == {"until": s + 600}                                # текущее состояние осталось
    files = {p.name: p.read_text() for p in mem.glob("*.md")}
    assert "в окне" not in files[f"день-{day}.md"] and "после" in files[f"день-{day}.md"]
    assert "событие окна" not in files[f"{day}.md"] and "событие после" in files[f"{day}.md"]
    assert "Резюме" in files[f"{day}.md"]                                       # день не покрыт целиком — резюме не режем
    assert any(f"{day}.md" in x for x in rep["review"])
    assert "заметка дня" in files["друзья.md"] and "старая" in files["друзья.md"] and any("друзья.md" in x for x in rep["review"])
    assert os.path.isfile(os.path.join(rep["backup"], "db.sqlite")) and os.path.isfile(os.path.join(rep["backup"], f"день-{day}.md"))
    assert rep["backups"] == ["old-copy"]                                       # копия, сделанная после начала окна, — в списке
    assert (state_dir(eng.cfg) / "backups" / "old-copy" / "f.md").exists()      # копии не удаляются этой командой


def test_forget_backup_list_names_copies_made_after_window_start(tmp_path):
    from app.persona import state_dir
    from core.core import forget
    eng, _ = make(tmp_path, extra={**OPEN, "paths": {"state": str(tmp_path / "st")}})
    s, u = _window(eng)
    bk = state_dir(eng.cfg) / "backups"
    for name, age in (("fresh", 0), ("ancient", 30 * 86400)):
        d = bk / name
        d.mkdir(parents=True)
        (d / "f").write_text("x")
        os.utime(d / "f", (time.time() - age,) * 2)
        os.utime(d, (time.time() - age,) * 2)
    rep = forget.forget(octx(eng), s, u)
    assert rep["backups"] == ["fresh"] and (bk / "fresh" / "f").exists()


def test_forget_whole_day_removes_summary_and_notes(tmp_path, monkeypatch):
    from core.core import forget
    monkeypatch.setattr(forget, "MAX_WINDOW_H", 48)
    from core.life import state as S
    eng, _ = make(tmp_path, extra={**OPEN, "paths": {"state": str(tmp_path / "st")}})
    s, u = _window(eng)
    day, mem = _fill(eng, s, u, tmp_path)
    a, b = forget._day_span(S.his_tz(octx(eng)), day)
    forget.forget(octx(eng), a, b)
    assert "Резюме" not in (mem / f"{day}.md").read_text()
    assert "заметка дня" not in (mem / "друзья.md").read_text() and "старая" in (mem / "друзья.md").read_text()


def test_forget_only_chats_leaves_other_chats(tmp_path):
    from core.core import forget
    eng, _ = make(tmp_path, extra=OPEN)
    s, u = _window(eng)
    eng.db.add_message(OWNER, "in", "личка", sender_id=OWNER, ts=s + 10)
    eng.db.add_message(GROUP, "in", "группа", sender_id=GUEST, ts=s + 10)
    eng.db.set("scene:card", {"ts": s + 10})
    forget.forget(octx(eng), s, u, chats=[GROUP])
    assert [r["text"] for r in eng.db.conn.execute("SELECT text FROM messages")] == ["личка"]
    assert eng.db.get("scene:card") == {"ts": s + 10}


def test_scrub_keeps_what_is_outside():
    from core.core.forget import scrub
    assert scrub({"a": 1, "b": [5, 100, [100, "x"]], "c": {"ts": 100}, "d": {"x": 1}}, 90, 110) == {"a": 1, "b": [5], "d": {"x": 1}}
    assert scrub(True, 0, 9) is True


def test_forget_keeps_state_roots_and_current_fields(tmp_path):
    from core.core import forget
    eng, _ = make(tmp_path, extra=OPEN)
    s, u = _window(eng)
    eng.db.set("attitude", {"people": {"7": {"name": "Bob", "events": [{"ts": s + 5, "kind": "a"}, {"ts": u + 99, "kind": "b"}]}},
                            "checked": {"x": 1}, "last_complain": s + 6})
    eng.db.set("dayplan", {"date": "2026-12-01", "items": [1], "made": u + 500})        # план другого времени — жив
    forget.forget(octx(eng), s, u)
    att = eng.db.get("attitude")
    assert att["checked"] == {"x": 1} and att["people"]["7"]["name"] == "Bob" and "last_complain" not in att
    assert [e["kind"] for e in att["people"]["7"]["events"]] == ["b"]
    assert eng.db.get("dayplan")["made"] == u + 500


def test_forget_with_chats_leaves_shared_files_and_lists_them(tmp_path):
    from core.core import forget
    eng, _ = make(tmp_path, extra={**OPEN, "paths": {"state": str(tmp_path / "st")}})
    s, u = _window(eng)
    day, mem = _fill(eng, s, u, tmp_path)
    before = {p.name: p.read_text() for p in mem.glob("*.md")}
    rep = forget.forget(octx(eng), s, u, chats=[GROUP])
    assert {p.name: p.read_text() for p in mem.glob("*.md")} == before and rep["files"] == {}
    assert any(f"день-{day}.md" in x for x in rep["review"]) and any("друзья.md" in x for x in rep["review"])


def test_forget_keeps_day_summaries_and_lists_them(tmp_path):
    from core.core import forget
    eng, _ = make(tmp_path, extra=OPEN)
    s, u = _window(eng)
    eng.db.add_summary("day", "итог дня", chat_id=OWNER, period="2026-12-19")
    eng.db.conn.execute("UPDATE summaries SET ts=?", (s + 5,))
    rep = forget.forget(octx(eng), s, u)
    assert eng.db.conn.execute("SELECT COUNT(*) FROM summaries").fetchone()[0] == 1
    assert any("day summaries" in x for x in rep["review"])


def test_parse_window(tmp_path):
    from core.core import forget
    eng, _ = make(tmp_path, extra=OPEN)
    c = octx(eng)
    from datetime import datetime
    from zoneinfo import ZoneInfo
    now = datetime(2026, 12, 21, 12, 0, tzinfo=ZoneInfo("Europe/Warsaw")).timestamp()
    s, u = forget.parse_window(c, "14:00–16:30 20.12", now)
    assert (u - s) == 9000 and datetime.fromtimestamp(s, ZoneInfo("Europe/Warsaw")).day == 20
    s, u = forget.parse_window(c, "9:00-10:00 2026-12-19", now)
    assert datetime.fromtimestamp(s, ZoneInfo("Europe/Warsaw")).day == 19
    s, u = forget.parse_window(c, "23:30–00:20", now)                           # через полночь, без даты: вчера (сегодня ещё не наступило)
    assert (u - s) == 3000 and datetime.fromtimestamp(s, ZoneInfo("Europe/Warsaw")).day == 20
    assert "split" in forget.parse_window(c, "01:00–20:00 20.12", now)
    assert "Say the window" in forget.parse_window(c, "вчера", now)
    assert "not a valid" in forget.parse_window(c, "25:00–26:00", now)


async def test_forget_command_needs_confirmation_and_owner(tmp_path):
    from core.core import forget
    eng, ch = make(tmp_path, extra=OPEN)
    s, u = _window(eng)
    eng.db.add_message(OWNER, "in", "внутри", sender_id=OWNER, ts=s + 10)
    from core.life import state as S
    tz = S.his_tz(octx(eng))
    day = S.day(tz, s)
    cmd = f"/забыть {S.hm(tz, s)}–{S.hm(tz, u)} {day}"
    from app.engine import Ctx
    guest = Ctx(eng, GUEST, "guest", GUEST, [])
    assert await forget.forget_cmd(guest, msg(GUEST, cmd)) is None
    assert await forget.forget_cmd(octx(eng), msg(GROUP, cmd)) is None          # в группе — нет
    assert await forget.forget_cmd(octx(eng), msg(OWNER, "/забыть да")) == "drop"
    assert "Nothing to confirm" in ch.sent[-1][1]
    assert await forget.forget_cmd(octx(eng), msg(OWNER, cmd)) == "drop"
    assert "Send /forget yes" in ch.sent[-1][1] and "messages 1" in ch.sent[-1][1]
    assert eng.db.conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 1          # пока ничего не стёрто
    eng.db.set(forget.PENDING, {**eng.db.get(forget.PENDING), "at": time.time() - 3600})     # просрочено
    await forget.forget_cmd(octx(eng), msg(OWNER, "/forget yes"))
    assert "Nothing to confirm" in ch.sent[-1][1] and eng.db.conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 1
    await forget.forget_cmd(octx(eng), msg(OWNER, cmd))
    await forget.forget_cmd(octx(eng), msg(OWNER, "/забыть да"))
    assert eng.db.conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 0 and "Forgotten" in ch.sent[-1][1]
    assert eng.db.get(forget.PENDING) is None



# --- 6б. один план на подтверждение и на стирание; вход мысли после окна -----------------------------------------

def _ev(eng, kind, ts, chat=OWNER):
    eng.db.conn.execute("INSERT INTO events(ts, kind, data) VALUES (?, ?, ?)", (ts, kind, json.dumps({"chat": chat})))


def _kinds(eng, *kinds):
    return sorted((r["kind"], round(r["ts"])) for r in eng.db.conn.execute(
        f"SELECT kind, ts FROM events WHERE kind IN ({','.join('?' * len(kinds))})", kinds))


def test_forget_erases_think_input_and_brain_from_window_start_in_every_chat(tmp_path):
    from core.core import forget
    eng, _ = make(tmp_path, extra=OPEN)
    s, u = _window(eng)
    for kind in ("think_input", "brain", "thought"):
        _ev(eng, kind, s - 600, OWNER)            # before the window — stays
        _ev(eng, kind, s + 600, GROUP)            # in the window of another chat
        _ev(eng, kind, u + 7200, GROUP)           # after the window, other chat — a snapshot may carry window lines
    forget.forget(octx(eng), s, u, chats=[OWNER])
    assert _kinds(eng, "think_input") == [("think_input", round(s - 600))]
    assert _kinds(eng, "brain") == [("brain", round(s - 600))]
    # `thought` (R69): as before — only in the window and in the chosen chat; after the window it stays
    assert _kinds(eng, "thought") == [("thought", round(s - 600)), ("thought", round(s + 600)), ("thought", round(u + 7200))]
    forget.forget(octx(eng), s, u)
    assert _kinds(eng, "thought") == [("thought", round(s - 600)), ("thought", round(u + 7200))]


def _sow_all(eng, s, u):
    _fill(eng, s, u, None)
    eng.db.conn.execute("INSERT INTO pic_sent(pic_id, chat_id, ts) VALUES (1, ?, ?)", (OWNER, s + 5))
    eng.db.conn.execute("INSERT INTO pic_sent(pic_id, chat_id, ts) VALUES (2, ?, ?)", (OWNER, u + 5))
    eng.db.conn.execute("UPDATE sessions SET started=? WHERE chat_id=?", (s + 30, OWNER))
    for kind in ("think_input", "brain", "thought", "tool_error"):
        for ts in (s - 60, s + 60, u + 600):
            _ev(eng, kind, ts, GROUP if ts > u else OWNER)


def test_plan_equals_what_the_erasing_removes_for_every_kind(tmp_path):
    from core.core import forget
    from core.core.forget_plan import forget_plan
    from core.life import state as S
    eng, _ = make(tmp_path, extra={**OPEN, "paths": {"state": str(tmp_path / "st")}})
    s, u = _window(eng)
    _sow_all(eng, s, u)
    plan = forget_plan(eng.db, (s, u), tz=S.his_tz(octx(eng)))
    want = dict(plan.counts)
    assert all(want[k] > 0 for k in ("messages", "history", "events", "pic_sent", "summaries", "sessions", "think_input", "brain")), want
    rep = forget.forget(octx(eng), s, u)
    for k, n in want.items():
        assert rep[k] == n, (k, want, rep)
    assert want["think_input"] == 2 and want["brain"] == 2          # in the window and after it, not before


async def test_confirmation_lists_every_kind_and_says_the_brain_chat_is_not_erased(tmp_path):
    from core.core import forget
    from core.life import state as S
    eng, ch, s, u = _cmd_env(tmp_path)
    _sow_all(eng, s, u)
    tz = S.his_tz(octx(eng))
    await forget.forget_cmd(octx(eng), msg(OWNER, f"/забыть {S.hm(tz, s)}–{S.hm(tz, u)} {S.day(tz, s)}"))
    text = ch.sent[-1][1]
    for word in ("now:", "pic_sent 1", "summaries 1", "sessions 1", "think_input 2", "brain 2", "messages "):
        assert word in text, (word, text)
    assert "Telegram" in text and "not erased" in text
    assert "Also cleared for this period: the day journal, state keys, memory files (not counted above)." in text


async def test_yes_reports_what_appeared_since_the_confirmation(tmp_path):
    from core.core import forget
    from core.life import state as S
    eng, ch, s, u = _cmd_env(tmp_path)
    _sow_all(eng, s, u)
    tz = S.his_tz(octx(eng))
    await forget.forget_cmd(octx(eng), msg(OWNER, f"/забыть {S.hm(tz, s)}–{S.hm(tz, u)} {S.day(tz, s)}"))
    _ev(eng, "think_input", u + 900, GROUP)                         # during the wait
    await forget.forget_cmd(octx(eng), msg(OWNER, "/забыть да"))
    text = ch.sent[-1][1]
    assert "added since the confirmation: think_input +1" in text and "LESS" not in text
    assert _kinds(eng, "think_input") == [("think_input", round(s - 60))]


async def test_yes_says_so_when_less_is_erased_than_the_confirmation_promised(tmp_path):
    from core.core import forget
    eng, ch, s, u = _cmd_env(tmp_path)
    eng.db.add_message(OWNER, "in", "внутри", sender_id=OWNER, ts=s + 10)
    eng.db.set(forget.PENDING, {"since": s, "until": u, "at": time.time(), "plan": {"messages": 3}})
    await forget.forget_cmd(octx(eng), msg(OWNER, "/забыть да"))
    text = ch.sent[-1][1]
    assert "LESS" in text and "messages 3" in text and "forget-" in text


def test_plain_forget_leaves_other_chats_and_other_event_kinds_outside_the_window(tmp_path):
    from core.core import forget
    eng, _ = make(tmp_path, extra=OPEN)
    s, u = _window(eng)
    for ts in (s - 600, u + 600):
        eng.db.add_message(GROUP, "in", "чужой чат", sender_id=GUEST, ts=ts)
        for kind in ("tool_error", "usage", "thought"):
            _ev(eng, kind, ts, GROUP)
    forget.forget(octx(eng), s, u)
    assert eng.db.conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 2
    assert eng.db.conn.execute("SELECT COUNT(*) FROM events WHERE kind IN ('tool_error','usage','thought')").fetchone()[0] == 6


def test_failure_inside_the_plan_rolls_the_whole_database_back(tmp_path, monkeypatch):
    import pytest
    from core.core import forget, forget_plan
    eng, _ = make(tmp_path, extra={**OPEN, "paths": {"state": str(tmp_path / "st")}})
    s, u = _window(eng)
    _sow_all(eng, s, u)
    tables = ("messages", "history", "summaries", "events", "sessions", "pic_sent", "state")
    count = lambda: {t: [tuple(r) for r in eng.db.conn.execute(f"SELECT * FROM {t} ORDER BY 1,2,3")] for t in tables}
    before = count()
    real = forget_plan.Plan.erase

    def half(self, db):
        real(self, db)                               # some deletions already done ...
        raise RuntimeError("boom")                   # ... then it fails
    monkeypatch.setattr(forget_plan.Plan, "erase", half)
    with pytest.raises(forget.ForgetError):
        forget.forget(octx(eng), s, u)
    after = count()
    assert {t: len(v) for t, v in after.items()} == {t: len(v) for t, v in before.items()} and after == before


# --- 6а. защита окна, края, сводки, review, атомарность ------------------------------------------------------

def _snapshot(eng):
    db = eng.db
    return {t: [tuple(r) for r in db.conn.execute(f"SELECT * FROM {t} ORDER BY 1,2,3").fetchall()]
            for t in ("messages", "history", "summaries", "events", "state", "sessions", "pic_sent")}


def test_forget_refuses_bad_windows_before_deleting_anything(tmp_path):
    import pytest
    from app.persona import state_dir
    from core.core import forget
    eng, _ = make(tmp_path, extra={**OPEN, "paths": {"state": str(tmp_path / "st")}})
    s, u = _window(eng)
    _fill(eng, s, u, tmp_path)
    before = _snapshot(eng)
    mem = {p.name: p.read_text() for p in (state_dir(eng.cfg) / "memory").glob("*.md")}
    for a, b in ((u, s), (s, s), (s, s + 13 * HOUR), (None, u), (s, None), ("1", "2"), (float("nan"), u), (s, float("inf")),
                 (True, u), (0, 1e12)):
        with pytest.raises(ValueError):
            forget.forget(octx(eng), a, b)
    with pytest.raises(ValueError):
        forget.forget(octx(eng), s, u, chats=["x"])
    assert _snapshot(eng) == before
    assert {p.name: p.read_text() for p in (state_dir(eng.cfg) / "memory").glob("*.md")} == mem
    assert sorted(p.name for p in (state_dir(eng.cfg) / "backups").iterdir()) == ["old-copy"]     # даже папка копии не создана


def test_forget_window_edges_since_inside_until_outside(tmp_path):
    from app.persona import state_dir
    from core.core import forget
    from core.life import state as S
    eng, _ = make(tmp_path, extra={**OPEN, "paths": {"state": str(tmp_path / "st")}})
    tz = S.his_tz(octx(eng))
    s = dt_ts(tz, 2026, 12, 19, 14, 0)
    u = s + HOUR
    for ts, t in ((s - 1, "до"), (s, "ровно начало"), (u - 1, "почти конец"), (u, "ровно конец")):
        eng.db.add_message(OWNER, "in", t, sender_id=OWNER, ts=ts)
    eng.db.set("journal", [{"ts": s, "chat": OWNER, "label": "л", "text": "a", "private": False},
                           {"ts": u, "chat": OWNER, "label": "л", "text": "b", "private": False}])
    eng.db.set("grudge", {"1": {"ep": s}, "2": {"ep": u}})
    mem = state_dir(eng.cfg) / "memory"
    mem.mkdir(parents=True)
    (mem / "день-2026-12-19.md").write_text("- 2026-12-19 13:59 л: до\n- 2026-12-19 14:00 л: начало\n- 2026-12-19 14:59 л: конец окна\n"
                                            "- 2026-12-19 15:00 л: после\n")
    forget.forget(octx(eng), s, u)
    assert [r["text"] for r in eng.db.conn.execute("SELECT text FROM messages ORDER BY ts")] == ["до", "ровно конец"]
    assert [e["text"] for e in eng.db.get("journal")] == ["b"] and list(eng.db.get("grudge")) == ["2"]
    left = (mem / "день-2026-12-19.md").read_text().splitlines()
    assert len(left) == 2 and left[0].endswith("л: до") and left[1].endswith("л: после")


def dt_ts(tz, y, mo, d, h, mi):
    import datetime as dt
    from zoneinfo import ZoneInfo
    return dt.datetime(y, mo, d, h, mi, tzinfo=ZoneInfo(tz)).timestamp()


def test_forget_summaries_period_recorded_derived_or_unknown(tmp_path):
    from core.core import forget
    from core.life import state as S
    eng, _ = make(tmp_path, extra=OPEN)
    tz = S.his_tz(octx(eng))
    s = dt_ts(tz, 2026, 12, 19, 14, 0)
    u = s + HOUR
    other = GUEST
    eng.db.add_message(OWNER, "in", "старое", sender_id=OWNER, ts=s - 3 * HOUR)
    eng.db.add_message(OWNER, "in", "в окне", sender_id=OWNER, ts=s + 600)
    eng.db.add_message(other, "in", "старое", sender_id=other, ts=s - 3 * HOUR)
    mk = lambda text, ts, chat=OWNER, period=None: _summary(eng, text, ts, chat, period)
    a = mk("из старых сообщений, сделана внутри окна", s + 60, chat=other)            # в её чате сообщений окна нет — не пересказывает
    mk("записанный день окна", s + 60, period="2026-12-19")
    c = mk("записанный другой день", u + 5 * 86400, period="2026-12-01")
    d = mk("до окна", s - 86400)
    e = mk("без чата и периода", u + 100, chat=None)
    mk("выведенный период с окном", u + 200)                                       # от первого сообщения чата до себя
    mk("записанные секунды", u + 300, period=f"{int(s)}..{int(u)}")
    h = mk("секунды мимо окна", u + 300, period=f"{int(s) - 99999}..{int(s) - 1000}")
    rep = forget.forget(octx(eng), s, u)
    assert {r["id"] for r in eng.db.conn.execute("SELECT id FROM summaries")} == {a, c, d, e, h}
    assert rep["summaries"] == 3 and all("for the period" in x for x in rep["summaries_erased"]) and rep["summaries_left"] == [e]
    listed = " ".join(rep["review"])
    assert f"summary #{e}" in listed and f"summary #{a}" not in listed and "period is unknown" in listed


def _summary(eng, text, ts, chat, period):
    i = eng.db.add_summary("compaction", text, chat_id=chat, period=period)
    eng.db.conn.execute("UPDATE summaries SET ts=? WHERE id=?", (ts, i))
    return i


def test_forget_summaries_derived_period_starts_after_previous_summary(tmp_path):
    from core.core import forget
    from core.life import state as S
    eng, _ = make(tmp_path, extra=OPEN)
    tz = S.his_tz(octx(eng))
    s = dt_ts(tz, 2026, 12, 19, 14, 0)
    u = s + HOUR
    eng.db.add_message(OWNER, "in", "в окне", sender_id=OWNER, ts=s + 600)
    _summary(eng, "прошлая", s + 1200, OWNER, None)          # сжатие после окна — её период кончается позже, но начинается с первого сообщения
    nxt = _summary(eng, "следующая, уже после окна", u + 7200, OWNER, None)      # период (prev, nxt] окна не содержит
    rep = forget.forget(octx(eng), s, u)
    assert {r["id"] for r in eng.db.conn.execute("SELECT id FROM summaries")} == {nxt} and rep["summaries"] == 1


def test_forget_review_lists_files_state_and_clears_pic_sent_and_cursor(tmp_path):
    from app.persona import state_dir
    from core.core import forget
    eng, _ = make(tmp_path, extra={**OPEN, "paths": {"state": str(tmp_path / "st")}})
    s, u = _window(eng)
    st = state_dir(eng.cfg)
    (st / "memory").mkdir(parents=True)
    for rel in ("MEMORY.md", "memory/relationship.md", "memory/близость.md", "memory/о себе.md", "memory/юмор.md"):
        (st / rel).write_text("x")
    os.utime(st / "memory/о себе.md", (s - 86400,) * 2)                         # правили до окна — в review не попадёт
    eng.db.conn.executescript("INSERT INTO pic_sent(pic_id, chat_id, ts) VALUES (1, 1, 0);")
    eng.db.conn.execute("UPDATE pic_sent SET ts=?", (s + 5,))
    eng.db.conn.execute("INSERT INTO pic_sent(pic_id, chat_id, ts) VALUES (2, 1, ?)", (u + 5,))
    eng.db.set("journal:cursor", {str(OWNER): s + 100, str(GROUP): u + 100})
    for k in ("contacts", "names", "rel:absence", "join:note", "feedback:seen"):
        eng.db.set(k, {"x": 1})
    rep = forget.forget(octx(eng), s, u)
    text = "\n".join(rep["review"])
    for name in ("MEMORY.md", "relationship.md", "близость.md", "юмор.md"):
        assert name in text, name
    assert "о себе.md" not in text
    for k in ("contacts", "names", "rel:absence", "join:note", "feedback:seen"):
        assert f"«{k}»" in text
    assert [r["pic_id"] for r in eng.db.conn.execute("SELECT pic_id FROM pic_sent")] == [2] and rep["pic_sent"] == 1
    assert eng.db.get("journal:cursor") == {str(OWNER): s, str(GROUP): u + 100}      # внутри окна — сдвинут к началу


def test_every_state_key_the_engine_writes_is_scrubbed_or_explicitly_excepted():
    """Новый ключ state, который пишет движок, надо отнести: в SCRUB_KEYS/REVIEW_KEYS (в нём время событий) или в список
    исключений ниже (настройки, ид, текущее состояние)."""
    import re
    from pathlib import Path
    from core.core import forget
    handled = ("journal", "journal:cursor", "forget:pending")
    except_ = (
        "activity", "avatar", "behavior.", "bot:", "boundaries", "builder.stats", "busy", "chat_kind:", "debug.", "dayplan:tried",
        "feedback:", "flirt:allow", "join:via_link", "forward:sent", "gallery", "group:", "lang:", "memes:chats", "mode", "mood:checked",
        "panel:build", "pause:", "persona.dir", "photogen", "plugins.", "promises", "qhabit:", "sleep", "sticker_find", "stickers",
        "tease:done", "tg:", "owner_asked:", "turn:last_in:", "recover:tries:", "owner_asked:", "thoughts_off", "thoughts:", "trainer", "ideas", "vision:", "dayplan")
    root = Path(__file__).resolve().parent.parent
    keys: dict[str, str] = {}
    for sub in ("app", "core", "plugins"):
        for f in (root / sub).rglob("*.py"):
            t = f.read_text(encoding="utf-8")
            for m in re.finditer(r'\.set\(\s*f?"([^"]+)"', t):
                keys[m[1].split("{")[0]] = f.name
            for m in re.finditer(r'^[A-Z_]*KEY\w*\s*=\s*"([^"]+)"', t, re.M):
                keys[m[1]] = f.name
    assert len(keys) > 40
    def known(k):                                   # имя целиком или с границей «:» / «.»: «ideas» не покрывает «ideasX»
        if k.startswith(forget.SCRUB_KEYS + forget.REVIEW_KEYS):
            return True
        return any(k == e or k.startswith(e if e[-1] in ":." else e + ":") for e in handled + except_)
    bad = sorted(f"{k} ({f})" for k, f in keys.items() if k and not known(k))
    for k in ("ideas", "trainer", "dayplan", "thoughts_off", "thoughts:digest_hour"):      # префиксы из спеки — действительно есть и покрыты
        assert k in keys and known(k), k
    assert not known("ideasX") and not known("trainerX")
    assert not bad, f"classify these state keys in forget.SCRUB_KEYS or the exception list: {bad}"


def _cmd_env(tmp_path):
    eng, ch = make(tmp_path, extra={**OPEN, "paths": {"state": str(tmp_path / "st")}})
    s, u = _window(eng)
    return eng, ch, s, u


async def test_forget_failure_on_files_rolls_back_database_and_says_half_erased(tmp_path, monkeypatch):
    from app.persona import state_dir
    from core.core import forget
    eng, ch, s, u = _cmd_env(tmp_path)
    day, mem = _fill(eng, s, u, tmp_path)
    before_db = _snapshot(eng)
    before_files = {p.name: p.read_text() for p in mem.glob("*.md")}
    calls = []

    def boom(a, b):
        calls.append(a)
        if len(calls) == 2:
            raise OSError("disk full")
        os.rename(a, b)
    monkeypatch.setattr(forget.os, "replace", boom)
    eng.db.set(forget.PENDING, {"since": s, "until": u, "at": time.time()})
    assert await forget.forget_cmd(octx(eng), msg(OWNER, "/забыть да")) == "drop"
    assert len(calls) == 2
    assert _snapshot(eng).keys() == before_db.keys()
    for t in ("messages", "history", "summaries", "events", "sessions", "pic_sent"):
        assert _snapshot(eng)[t] == before_db[t], t
    answer = ch.sent[-1][1]
    assert "half-erased" in answer and "disk full" in answer and "forget-" in answer and "rolled back" in answer
    assert eng.db.get(forget.PENDING) is not None                                  # можно повторить
    assert not list(mem.glob(".*forget-tmp"))                                      # временные файлы убраны
    copy = next((state_dir(eng.cfg) / "backups").glob("forget-*"))
    assert (copy / "db.sqlite").is_file()
    for name, text in {p.name: p.read_text() for p in copy.glob("*.md")}.items():
        assert text == before_files[name]                                          # копия — до правки


def test_forget_failure_while_staging_touches_nothing(tmp_path, monkeypatch):
    import pytest
    from core.core import forget
    eng, ch, s, u = _cmd_env(tmp_path)
    day, mem = _fill(eng, s, u, tmp_path)
    before = _snapshot(eng)
    files = {p.name: p.read_text() for p in mem.glob("*.md")}
    monkeypatch.setattr(forget, "_stage", lambda edits: (_ for _ in ()).throw(OSError("no space")))
    with pytest.raises(forget.ForgetError) as e:
        forget.forget(octx(eng), s, u)
    assert "nothing was erased" in str(e.value) and "forget-" in e.value.backup
    assert _snapshot(eng) == before and {p.name: p.read_text() for p in mem.glob("*.md")} == files


async def test_forget_command_tells_when_the_copy_expires_and_copy_command_deletes_it(tmp_path):
    from app.persona import state_dir
    from core.core import forget
    eng, ch, s, u = _cmd_env(tmp_path)
    eng.db.add_message(OWNER, "in", "внутри", sender_id=OWNER, ts=s + 10)
    eng.db.set(forget.PENDING, {"since": s, "until": u, "at": time.time()})
    await forget.forget_cmd(octx(eng), msg(OWNER, "/forget yes"))
    answer = ch.sent[-1][1]
    assert "stays until" in answer and "/forget copy" in answer and "/забыть копию" in answer
    bk = state_dir(eng.cfg) / "backups"
    assert len(list(bk.glob("forget-*"))) == 1 and eng.db.get(forget.PENDING) is None
    from app.engine import Ctx
    assert await forget.forget_cmd(Ctx(eng, GUEST, "guest", GUEST, []), msg(GUEST, "/забыть копию")) is None     # чужому — нет
    assert len(list(bk.glob("forget-*"))) == 1
    assert await forget.forget_cmd(octx(eng), msg(GROUP, "/забыть копию")) is None                             # в группе — нет
    (bk / "restart-20260101-000000").mkdir()
    assert await forget.forget_cmd(octx(eng), msg(OWNER, "/забыть копию")) == "drop"
    assert "Deleted copies" in ch.sent[-1][1] and not list(bk.glob("forget-*")) and (bk / "restart-20260101-000000").is_dir()
    await forget.forget_cmd(octx(eng), msg(OWNER, "/забыть копию"))
    assert "no copies" in ch.sent[-1][1]


async def test_forget_bad_pending_window_is_refused_and_dropped(tmp_path):
    from core.core import forget
    eng, ch, s, u = _cmd_env(tmp_path)
    eng.db.add_message(OWNER, "in", "внутри", sender_id=OWNER, ts=s + 10)
    eng.db.set(forget.PENDING, {"since": u, "until": s, "at": time.time()})
    await forget.forget_cmd(octx(eng), msg(OWNER, "/забыть да"))
    assert "Refused" in ch.sent[-1][1] and eng.db.conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 1
    assert eng.db.get(forget.PENDING) is None


async def test_forget_commands_wait_for_the_memory_lock_and_say_so(tmp_path):
    import asyncio
    from core.core import forget
    from core.life import memlock
    eng, ch, s, u = _cmd_env(tmp_path)
    eng.db.add_message(OWNER, "in", "внутри", sender_id=OWNER, ts=s + 10)
    for text in ("/забыть да", "/forget copy", "/forget summaries 1"):
        eng.db.set(forget.PENDING, {"since": s, "until": u, "at": time.time()})
        n = len(ch.sent)
        async with memlock.lock():
            task = asyncio.ensure_future(forget.forget_cmd(octx(eng), msg(OWNER, text)))
            await asyncio.sleep(0.05)
            assert not task.done(), text
            assert "Waiting for a background memory job" in ch.sent[n][1] and len(ch.sent) == n + 1
        assert await asyncio.wait_for(task, 5) == "drop" and len(ch.sent) >= n + 2, text
    assert eng.db.conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 0           # «да» выполнилось после замка


async def test_forget_summaries_command_erases_named_ones_with_a_copy_and_unknown_ones_are_advertised(tmp_path):
    from app.persona import state_dir
    from app.engine import Ctx
    from core.core import forget
    eng, ch, s, u = _cmd_env(tmp_path)
    a = _summary(eng, "пересказ без периода", u + 5, None, None)
    k = _summary(eng, "чужая", u + 6, OWNER, "2026-01-01")
    eng.db.set(forget.PENDING, {"since": s, "until": u, "at": time.time()})
    await forget.forget_cmd(octx(eng), msg(OWNER, "/забыть да"))
    assert f"/forget summaries {a}" in ch.sent[-1][1] and "NOT erased" in ch.sent[-1][1]
    assert {r["id"] for r in eng.db.conn.execute("SELECT id FROM summaries")} == {a, k}
    assert await forget.forget_cmd(Ctx(eng, GUEST, "guest", GUEST, []), msg(GUEST, f"/забыть сводки {a}")) is None
    assert await forget.forget_cmd(octx(eng), msg(GROUP, f"/forget summaries {a}")) is None
    bk = state_dir(eng.cfg) / "backups"
    for c in list(bk.glob("forget-*")):
        import shutil
        shutil.rmtree(c)
    await forget.forget_cmd(octx(eng), msg(OWNER, f"/забыть сводки {a}"))
    assert "Erased summaries: 1" in ch.sent[-1][1] and f"summary #{a} for the period" in ch.sent[-1][1]
    assert {r["id"] for r in eng.db.conn.execute("SELECT id FROM summaries")} == {k}
    assert len(list(bk.glob("forget-*/db.sqlite"))) == 1                                   # копия перед стиранием
    await forget.forget_cmd(octx(eng), msg(OWNER, "/forget summaries 999"))
    assert "Erased summaries: 0" in ch.sent[-1][1]


# --- 6б. полночь: файл дня назван по дню записи -------------------------------------------------------------

def test_journal_line_after_midnight_about_yesterday_evening_is_forgotten(tmp_path, monkeypatch):
    import app.timeutil
    from app.persona import state_dir
    from core.core import forget
    from core.life import journal
    from core.life import state as S
    eng, _ = make(tmp_path, extra={**OPEN, "paths": {"state": str(tmp_path / "st")}})
    tz = S.his_tz(octx(eng))
    ev = dt_ts(tz, 2026, 12, 19, 23, 50)                 # событие вечером 19-го
    wrote = dt_ts(tz, 2026, 12, 20, 0, 10)               # записано в дневник уже 20-го
    monkeypatch.setattr(app.timeutil, "clock", lambda: wrote)
    journal._write_file(octx(eng), [{"ts": ev, "chat": OWNER, "label": "л", "text": "вечерний разговор", "private": False},
                                    {"ts": wrote - 60, "chat": OWNER, "label": "л", "text": "уже ночью", "private": False}])
    p = state_dir(eng.cfg) / "memory" / "день-2026-12-20.md"
    assert "- 2026-12-19 23:50 л: вечерний разговор" in p.read_text()               # время события полное
    forget.forget(octx(eng), dt_ts(tz, 2026, 12, 19, 23, 40), dt_ts(tz, 2026, 12, 19, 23, 55))
    assert "вечерний" not in p.read_text() and "уже ночью" in p.read_text()


def test_old_hhmm_format_after_midnight_is_still_found(tmp_path):
    from app.persona import state_dir
    from core.core import forget
    from core.life import state as S
    eng, _ = make(tmp_path, extra={**OPEN, "paths": {"state": str(tmp_path / "st")}})
    tz = S.his_tz(octx(eng))
    mem = state_dir(eng.cfg) / "memory"
    mem.mkdir(parents=True)
    p = mem / "день-2026-12-20.md"
    p.write_text("# Day\n\n- 23:50 л: вчерашний вечер\n- 00:20 л: ночь сегодня\n- 09:00 л: утро\n")     # старый формат, без даты
    forget.forget(octx(eng), dt_ts(tz, 2026, 12, 19, 23, 40), dt_ts(tz, 2026, 12, 19, 23, 55))
    assert p.read_text() == "# Day\n\n- 00:20 л: ночь сегодня\n- 09:00 л: утро\n"
    # одна строка, без соседей: «позже времени записи файла» — тоже вчерашняя
    q = mem / "день-2026-12-21.md"
    q.write_text("- 23:45 л: одинокая\n")
    ts = dt_ts(tz, 2026, 12, 21, 0, 5)
    os.utime(q, (ts, ts))
    forget.forget(octx(eng), dt_ts(tz, 2026, 12, 20, 23, 40), dt_ts(tz, 2026, 12, 20, 23, 55))
    assert "одинокая" not in q.read_text()
    r = mem / "день-2026-12-22.md"                          # то же время в тот же день — не трогаем
    r.write_text("- 23:45 л: своя\n")
    forget.forget(octx(eng), dt_ts(tz, 2026, 12, 20, 23, 40), dt_ts(tz, 2026, 12, 20, 23, 55))
    assert "своя" in r.read_text()


# --- 7. уборка -----------------------------------------------------------------------------------------------

def _mk(bk, name, text="x", age_days=0.0, now=None):
    """Запись в backups/. age_days задаёт только mtime (как у copy2): возраст по имени или ctime от него не зависит."""
    p = bk / name
    p.parent.mkdir(parents=True, exist_ok=True)
    if name.endswith(".md"):
        p.write_text(text)
    else:
        p.mkdir()
        (p / "f.md").write_text(text)
    t = (now or time.time()) - age_days * 86400
    for x in ([p, p / "f.md"] if p.is_dir() else [p]):
        os.utime(x, (t, t))
    return p


def _stamp(days_ago, now, tag=""):
    return time.strftime("%Y-%m-%d-%H%M%S", time.localtime(now - days_ago * 86400)) + tag


async def test_housekeeping_prunes_backups_and_unbounded_state(tmp_path):
    from app.persona import state_dir
    from core.life import housekeeping as H
    eng, _ = make(tmp_path, extra={**OPEN, "paths": {"state": str(tmp_path / "st")}})
    bk = state_dir(eng.cfg) / "backups"
    now = time.time()
    _mk(bk, _stamp(9, now, "-nightly"))
    _mk(bk, _stamp(2, now, "-nightly"))
    _mk(bk, "single.md", age_days=20)                       # без времени в имени: возраст по ctime (только что создан), не по mtime
    eng.db.set("feedback:seen", list(range(120)))
    eng.db.set("attitude", {"complain": [{"id": 1, "told": now - 2 * 86400}, {"id": 2, "told": now - 3600},
                                         {"id": 3, "told": None}], "queue": {}})
    eng.db.set("grudge", {"1": {"ep": now - 9 * 86400, "t_group": now - 8 * 86400, "group": True},
                          "2": {"ep": now - 86400, "logged": True}})
    await H.housekeeping(octx(eng))
    assert sorted(p.name for p in bk.iterdir()) == sorted([_stamp(2, now, "-nightly"), "single.md"])
    assert eng.db.get("feedback:seen") == list(range(70, 120))
    assert [c["id"] for c in eng.db.get("attitude")["complain"]] == [2, 3] and "queue" in eng.db.get("attitude")
    assert list(eng.db.get("grudge")) == ["2"]


async def test_housekeeping_keepdays_setting_and_zero_disables(tmp_path):
    from app.persona import state_dir
    from core.life import housekeeping as H
    now = time.time()
    for keep, left in ((30, 2), (0, 2), (1, 1)):
        eng, _ = make(tmp_path / str(keep), extra={**OPEN, "paths": {"state": str(tmp_path / str(keep) / "st")},
                                                  "backups": {"keepDays": keep}})
        bk = state_dir(eng.cfg) / "backups"
        _mk(bk, _stamp(10, now, "-nightly"))
        _mk(bk, _stamp(0, now, "-nightly"))
        await H.housekeeping(octx(eng))
        assert len(list(bk.iterdir())) == left, keep


async def test_housekeeping_lone_copy_with_old_mtime_is_kept_and_links_are_skipped(tmp_path):
    from app.persona import state_dir
    from core.life import housekeeping as H
    eng, _ = make(tmp_path, extra={**OPEN, "paths": {"state": str(tmp_path / "st")}})
    bk = state_dir(eng.cfg) / "backups"
    now = time.time()
    src = tmp_path / "orig.md"
    src.write_text("данные")
    os.utime(src, (now - 400 * 86400,) * 2)
    bk.mkdir(parents=True)
    import shutil
    shutil.copy2(src, bk / "copy.md")                        # как _backup: mtime старый, а копия только что сделана
    outside = tmp_path / "outside"
    outside.mkdir()
    os.symlink(outside, bk / f"{_stamp(30, now)}-link")      # ссылка со старым именем — пропускается
    assert H.prune_backups(octx(eng)) == []
    assert (bk / "copy.md").exists() and outside.is_dir() and (bk / f"{_stamp(30, now)}-link").is_symlink()
    # одиночная копия с СТАРЫМ именем тоже остаётся: самая свежая своего вида
    lone = _mk(bk, _stamp(40, now, "-юмор.md"), age_days=40)
    assert H.prune_backups(octx(eng)) == [] and lone.exists()


async def test_housekeeping_keeps_newest_of_each_kind_and_stops_when_everything_is_old(tmp_path, caplog):
    from app.persona import state_dir
    from core.life import housekeeping as H
    eng, _ = make(tmp_path, extra={**OPEN, "paths": {"state": str(tmp_path / "st")}})
    bk = state_dir(eng.cfg) / "backups"
    now = time.time()
    names = [_stamp(40, now, "-nightly"), _stamp(30, now, "-nightly"), f"restart-{time.strftime('%Y%m%d-%H%M%S', time.localtime(now - 50 * 86400))}",
             _stamp(1, now, "-other")]
    for n in names:
        _mk(bk, n)
    gone = H.prune_backups(octx(eng))
    assert gone == [names[0]] and sorted(p.name for p in bk.iterdir()) == sorted(names[1:])   # новейший nightly, restart (один) и свежее — живы
    # все старше срока — скачок часов: ничего не удаляем, пишем в лог
    gone = H.prune_backups(octx(eng), now=now + 400 * 86400)
    assert gone == [] and len(list(bk.iterdir())) == 3
    assert any(json.loads(r["data"]).get("what") == "backups_all_old" for r in eng.db.events("housekeeping_skip"))


async def test_housekeeping_delete_failure_goes_to_log_not_to_gone(tmp_path, monkeypatch):
    from app.persona import state_dir
    from core.life import housekeeping as H
    eng, _ = make(tmp_path, extra={**OPEN, "paths": {"state": str(tmp_path / "st")}})
    bk = state_dir(eng.cfg) / "backups"
    now = time.time()
    old, new = _mk(bk, _stamp(20, now, "-nightly")), _mk(bk, _stamp(0, now, "-nightly"))

    def boom(p, *a, **k):
        raise PermissionError("denied")
    monkeypatch.setattr(H.shutil, "rmtree", boom)
    assert H.prune_backups(octx(eng)) == [] and old.exists() and new.exists()
    assert any(json.loads(r["data"])["name"] == old.name for r in eng.db.events("housekeeping_error"))


async def test_housekeeping_forget_copy_has_its_own_term_even_with_keepdays_zero(tmp_path):
    from app.persona import state_dir
    from core.life import housekeeping as H
    now = time.time()

    def name(hours):
        return "forget-" + time.strftime("%Y%m%d-%H%M%S", time.localtime(now - hours * 3600))
    for extra_cfg, keep_hours in (({"backups": {"keepDays": 0}}, 24), ({"backups": {"keepDays": 30}, "forget": {"keepCopyHours": 2}}, 2)):
        eng, _ = make(tmp_path / str(keep_hours), extra={**OPEN, "paths": {"state": str(tmp_path / str(keep_hours) / "st")}, **extra_cfg})
        bk = state_dir(eng.cfg) / "backups"
        old, fresh = _mk(bk, name(keep_hours + 1)), _mk(bk, name(keep_hours - 1))
        kept = _mk(bk, _stamp(100, now, "-nightly"), age_days=100)
        _mk(bk, _stamp(0, now, "-nightly"))
        await H.housekeeping(octx(eng))
        assert not old.exists() and fresh.exists() and kept.exists() or extra_cfg["backups"]["keepDays"] == 30, keep_hours
        assert not old.exists() and fresh.exists(), keep_hours
    # единственная копия «забыть период» старше срока удаляется (правило «оставить самую свежую» на неё не действует)
    eng, _ = make(tmp_path / "solo", extra={**OPEN, "paths": {"state": str(tmp_path / "solo" / "st")}})
    bk = state_dir(eng.cfg) / "backups"
    solo = _mk(bk, name(30))
    await H.housekeeping(octx(eng))
    assert not solo.exists()


async def test_housekeeping_newest_copy_made_after_a_forgotten_window_is_not_protected(tmp_path):
    from app.persona import state_dir
    from core.life import housekeeping as H
    eng, _ = make(tmp_path, extra={**OPEN, "paths": {"state": str(tmp_path / "st")}})
    bk = state_dir(eng.cfg) / "backups"
    now = time.time()
    before, after = _mk(bk, _stamp(40, now, "-nightly")), _mk(bk, _stamp(30, now, "-edit"))
    keep = _mk(bk, _stamp(50, now, "-trash"))                              # свежайшая своего вида, сделана ДО окна — остаётся
    _mk(bk, _stamp(0, now, "-nightly"))
    eng.db.set("forget:windows", [{"since": now - 35 * 86400, "until": now - 35 * 86400 + 3600, "at": now - 34 * 86400}])
    gone = H.prune_backups(octx(eng))
    assert sorted(gone) == sorted([before.name, after.name])                # «-edit» после окна — не бережётся, «-trash» до окна — бережётся
    assert keep.exists() and not after.exists() and not before.exists()
