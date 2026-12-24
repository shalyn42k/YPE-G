"""One decision "may she write first": core.life.state.can_initiate / record_initiate and the initiators that call them."""
from __future__ import annotations

import sys
import time

from app.engine import Ctx
from core.life import state as S
from tests.test_skills import GUEST, OWNER, make


def octx(eng):
    return Ctx(eng, OWNER, "owner", OWNER, [])


def _quiet(monkeypatch, on=True):
    monkeypatch.setattr(S, "quiet_now", lambda ctx: on)


def test_open_chat_is_allowed_and_logged(tmp_path):
    eng, _ = make(tmp_path)
    c = octx(eng)
    assert S.can_initiate(c, OWNER, "proactive") == (True, "")
    S.record_initiate(c, OWNER, "proactive")
    assert eng.db.events("initiate")


def test_second_initiator_in_the_same_chat_waits_the_gap(tmp_path):
    eng, _ = make(tmp_path)
    c = octx(eng)
    S.record_initiate(c, OWNER, "nudge")
    ok, why = S.can_initiate(c, OWNER, "ideas")                     # a different initiator, same chat
    assert not ok and "gap" in why
    assert S.can_initiate(c, 555, "ideas")[0]                       # another chat is not held
    eng.db.set("initiate:log", {str(OWNER): [time.time() - 21 * 60]})
    assert S.can_initiate(c, OWNER, "ideas")[0]                     # default gap is 20 min
    eng.cfg.data.setdefault("behavior", {})["initiateGapMin"] = 60
    assert not S.can_initiate(c, OWNER, "ideas")[0]


def test_skip_goes_to_the_brain_once(tmp_path):
    eng, _ = make(tmp_path)
    c = octx(eng)
    S.record_initiate(c, OWNER, "nudge")
    S.can_initiate(c, OWNER, "ideas")
    S.can_initiate(c, OWNER, "ideas")
    rows = [r for r in eng.db.events("decision") if '"initiate"' in r["data"]]
    assert len(rows) == 1 and '"skip"' in rows[0]["data"] and "gap" in rows[0]["data"]


def test_daily_limit_is_shared_by_all_initiators(tmp_path):
    eng, _ = make(tmp_path, extra={"behavior": {"initiateGapMin": 0, "initiatePerDay": 3}})
    c = octx(eng)
    for r in ("proactive", "nudge", "ideas"):
        assert S.can_initiate(c, OWNER, r)[0]
        S.record_initiate(c, OWNER, r)
    ok, why = S.can_initiate(c, OWNER, "complain")
    assert not ok and "daily limit" in why


def test_unanswered_ladder_in_the_owner_chat(tmp_path):
    eng, _ = make(tmp_path)
    now = time.time()
    eng.db.add_message(OWNER, "in", "привет", ts=now - 5000)
    for i in range(5):                                              # five bursts of hers, nobody answers
        eng.db.add_message(OWNER, "out", f"м{i}", ts=now - 4000 + i * 300)
    ok, why = S.can_initiate(octx(eng), OWNER, "proactive")
    assert not ok and "without an answer" in why
    assert S.can_initiate(octx(eng), 555, "proactive")[0]           # the ladder is only for the owner chat


def test_quiet_hours_cut_everyone_but_wake_up_and_timed_promise(tmp_path, monkeypatch):
    eng, _ = make(tmp_path)
    _quiet(monkeypatch)
    c = octx(eng)
    for r in ("proactive", "ideas", "complain", "promise", "snitch"):
        assert S.can_initiate(c, OWNER, r) == (False, "quiet hours")
    assert S.can_initiate(c, OWNER, "wake_up")[0] and S.can_initiate(c, OWNER, "promise_timed")[0]


def test_wake_up_and_timed_promise_ignore_gap_limit_and_ladder(tmp_path):
    eng, _ = make(tmp_path, extra={"behavior": {"initiatePerDay": 1}})
    c = octx(eng)
    now = time.time()
    eng.db.add_message(OWNER, "in", "привет", ts=now - 5000)
    for i in range(5):
        eng.db.add_message(OWNER, "out", f"м{i}", ts=now - 4000 + i * 300)
    S.record_initiate(c, OWNER, "proactive")
    assert not S.can_initiate(c, OWNER, "proactive")[0]
    assert S.can_initiate(c, OWNER, "wake_up")[0] and S.can_initiate(c, OWNER, "promise_timed")[0]


def test_trainer_does_not_eat_the_shared_log(tmp_path):
    eng, _ = make(tmp_path)
    c = octx(eng)
    assert S.can_initiate(c, OWNER, "trainer")[0]
    import inspect
    from plugins.learning import trainer
    assert "record_initiate" not in inspect.getsource(trainer)
    assert S.can_initiate(c, OWNER, "proactive")[0]                  # nothing was written for the other initiators


async def test_sore_does_not_bypass_the_ladder_in_proactive(tmp_path, monkeypatch):
    from core.life import grudge, proactive
    eng, ch = make(tmp_path, [], extra={"plugins": {"enabled": ["attitude"]}})
    now = time.time()
    eng.db.add_message(OWNER, "in", "привет", ts=now - 20 * 3600)
    for i in range(5):                                              # past the cap, a long time ago
        eng.db.add_message(OWNER, "out", f"м{i}", ts=now - 19 * 3600 + i * 300)
    monkeypatch.setattr(grudge, "owner_dm_reason", lambda ctx: "the owner ignores you but writes in a group")
    monkeypatch.setattr("random.random", lambda: 0.0)
    eng.db.set("proactive", {"day": S.day(S.his_tz(octx(eng))), "mood": "обычный", "k": 1, "sent": 0, "last": 0, "slot": 0})
    await proactive.proactive(octx(eng))
    assert ch.sent == [] and not eng.llm.reqs


async def test_complain_is_cut_by_quiet_hours_and_back_later_repeats(tmp_path, monkeypatch):
    eng, _ = make(tmp_path, extra={"plugins": {"enabled": ["attitude"]}})
    A = sys.modules[[h.module for h in eng.reg.hooks_for("notes") if h.module.endswith("attitude.attitude")][0]]
    said = []

    async def say(chat_id, prompt, role="chat", label=""):
        said.append(prompt)
        return ["ок"]
    eng.service_turn = say
    monkeypatch.setattr(A, "owner_pending", lambda ctx, report=None: ["someone was rude"])
    st = A._st(octx(eng))
    st["complain"] = [{"id": GUEST, "chat": GUEST, "kind": "x", "what": "w", "due": time.time() - 1, "told": None}]
    A._save(octx(eng), st)
    _quiet(monkeypatch)
    await A.complain(octx(eng))
    assert said == []
    _quiet(monkeypatch, False)
    await A.complain(octx(eng))
    assert len(said) == 1

    from core.life import back_later
    monkeypatch.setattr(back_later, "promise", lambda ctx, view: {"ts": time.time() - 7200, "due": time.time() - 3600, "text": "минут через 30"})
    monkeypatch.setattr(back_later, "cfg", lambda ctx: {"graceMin": 5, "holdMin": 30})
    said.clear()
    S.record_initiate(octx(eng), OWNER, "nudge")                    # the shared gap says no for now
    assert await back_later.check(octx(eng)) is True and said == []
    assert not (eng.db.get("backLater") or {}).get("reminded")      # not marked: tries again
    eng.db.set("initiate:log", {})
    assert await back_later.check(octx(eng)) is True and len(said) == 1


async def test_busy_reply_passes_whatever_the_other_conditions(tmp_path, monkeypatch):
    eng, _ = make(tmp_path, extra={"behavior": {"initiatePerDay": 1}})
    c = octx(eng)
    _quiet(monkeypatch)
    eng.db.set("busy", {"until": time.time() + 600})
    S.record_initiate(c, OWNER, "proactive")                        # gap and the daily limit are used up
    now = time.time()
    for i in range(5):
        eng.db.add_message(OWNER, "out", f"м{i}", ts=now - 4000 + i * 300)
    assert S.can_initiate(c, OWNER, "busy") == (True, "")


def test_sleep_pause_busy_and_engine_busy(tmp_path):
    eng, _ = make(tmp_path)
    c = octx(eng)
    eng.db.set(f"pause:{OWNER}", True)
    assert S.can_initiate(c, OWNER, "ideas")[1] == "chat paused"
    assert S.can_initiate(c, OWNER, "trainer")[0]                   # the trainer holds the pause itself
    eng.db.delete(f"pause:{OWNER}")
    eng.db.set("busy", {"until": time.time() + 600})
    assert S.can_initiate(c, OWNER, "ideas")[1] == "busy" and S.can_initiate(c, OWNER, "busy")[0]
    eng.db.delete("busy")
    eng.db.set("sleep", {"asleep": True, "wakeAt": time.time() + 3600})
    assert S.can_initiate(c, OWNER, "ideas")[1] == "asleep"


async def test_ideas_want_start_is_cut_by_quiet_hours(tmp_path, monkeypatch):
    eng, _ = make(tmp_path, extra={"plugins": {"enabled": ["ideas"]}})
    I = sys.modules[[h.module for h in eng.reg.hooks_for("notes") if h.module.endswith("ideas.ideas")][0]]
    me = octx(eng)
    st = I._st(me)
    st.update(ask={"text": "голос", "hook": "", "times": 1}, askAt=time.time() - 7200)
    I._save(me, st)
    monkeypatch.setattr("random.random", lambda: 0.0)
    said = []

    async def say(chat_id, prompt, role="chat", label=""):
        said.append(prompt)
        return ["ок"]
    eng.service_turn = say
    _quiet(monkeypatch)
    await I.want_start(me)
    assert said == [] and I._st(me)["ask"]                          # the wish stays for the morning
    _quiet(monkeypatch, False)
    await I.want_start(me)
    assert len(said) == 1 and eng.db.events("initiate")             # went out and is in the shared log


async def test_promise_without_an_hour_waits_for_morning_with_an_hour_does_not(tmp_path, monkeypatch):
    eng, _ = make(tmp_path, extra={"plugins": {"enabled": ["promises"]}})
    P = sys.modules[[h.module for h in eng.reg.hooks_for("turn_done") if h.module.endswith("promises.promises")][0]]
    me = octx(eng)
    said = []

    async def say(chat_id, prompt, role="chat", label=""):
        said.append(prompt)
        return ["ок"]
    eng.service_turn = say
    _quiet(monkeypatch)
    P._save(me, {"items": [{"what": "рассказать историю", "said": "завтра расскажу", "at": 1, "due": 1, "status": "open"}]})
    await P.keep(me)
    assert said == [] and P.open_items(me)                          # still open: tried again in 5 minutes
    P._save(me, {"items": [{"what": "рассказать историю", "said": "расскажу в 7:30", "at": 1, "due": 1, "status": "open"}]})
    await P.keep(me)
    assert len(said) == 1 and not P.open_items(me)


def test_asked_and_system_are_core_only_and_need_a_mark(tmp_path, monkeypatch):
    eng, _ = make(tmp_path, extra={"behavior": {"initiatePerDay": 1}})
    c = octx(eng)
    _quiet(monkeypatch)
    eng.db.set("busy", {"until": time.time() + 600})
    S.record_initiate(c, OWNER, "proactive")
    assert not S.can_initiate(c, OWNER, "asked")[0] and not S.can_initiate(c, OWNER, "system")[0]   # a plugin's string is an ordinary reason
    assert not S.core_initiate_ok(c, OWNER, "asked")[0]                                              # no mark from the core
    eng.db.set(f"owner_asked:{OWNER}", time.time())
    eng.db.set(f"system_urgent:{OWNER}", time.time())
    assert S.core_initiate_ok(c, OWNER, "asked") == (True, "") and S.core_initiate_ok(c, OWNER, "system") == (True, "")
    eng.db.set(f"owner_asked:{OWNER}", time.time() - 4 * 86400)                                      # a stale mark does not count
    assert not S.core_initiate_ok(c, OWNER, "asked")[0] and not S.core_initiate_ok(c, OWNER, "other")[0]
    eng.db.set(f"system_urgent:{OWNER}", time.time())
    eng.db.set(f"pause:{OWNER}", True)
    assert not S.core_initiate_ok(c, OWNER, "system")[0]


async def test_core_marks_the_owners_request_and_promises_use_it(tmp_path, monkeypatch):
    eng, _ = make(tmp_path, extra={"plugins": {"enabled": ["promises"]}, "behavior": {"initiatePerDay": 1}})
    P = sys.modules[[h.module for h in eng.reg.hooks_for("turn_done") if h.module.endswith("promises.promises")][0]]
    c = octx(eng)
    from tests.test_skills import msg
    for h in eng.reg.hooks_for("incoming"):
        if h.module.endswith("presence"):
            h.func(Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "напомни мне про врача")]), msg(OWNER, "напомни мне про врача"))
    assert eng.db.get(f"owner_asked:{OWNER}")
    said = []

    async def say(chat_id, prompt, role="chat", label=""):
        said.append(prompt)
        return ["ок"]
    eng.service_turn = say
    _quiet(monkeypatch)
    S.record_initiate(c, OWNER, "proactive")                          # gap and the daily limit are used up
    P._save(c, {"items": [{"what": "напомнить про врача", "said": "напомню", "at": 1, "due": 1, "status": "open", "asked": True}]})
    await P.keep(c)
    assert len(said) == 1                                             # the owner asked: it goes through
    P._save(c, {"items": [{"what": "рассказать историю", "said": "расскажу", "at": 1, "due": 1, "status": "open", "asked": False}]})
    await P.keep(c)
    assert len(said) == 1                                             # her own promise does not


def test_a_failing_block_hook_is_logged_and_skipped(tmp_path, caplog):
    from app.skills import Hook
    eng, _ = make(tmp_path)

    def bad(ctx, chat, reason):
        raise RuntimeError("boom")
    eng.reg.hooks.setdefault("initiate_block", []).append(Hook("initiate_block", bad, 100, "plugins.demo.demo"))
    with caplog.at_level("WARNING"):
        assert S.can_initiate(octx(eng), OWNER, "reach_out")[0]
    assert "plugins.demo.demo" in caplog.text


def test_mood_scales_the_daily_limit(tmp_path):
    eng, _ = make(tmp_path, extra={"behavior": {"initiateGapMin": 0, "initiatePerDay": 2}})
    c = octx(eng)
    eng.db.set("proactive", {"day": S.day(S.his_tz(c)), "mood": "тихий день", "k": 0.0})
    ok, why = S.can_initiate(c, OWNER, "proactive")
    assert not ok and "quiet day" in why
    assert S.can_initiate(c, OWNER, "wake_up")[0] and S.can_initiate(c, OWNER, "promise_timed")[0]    # the exceptions
    eng.db.set("proactive", {"day": S.day(S.his_tz(c)), "mood": "болтливый", "k": 1.8})
    for _ in range(3):
        assert S.can_initiate(c, OWNER, "proactive")[0]
        S.record_initiate(c, OWNER, "proactive")
    assert not S.can_initiate(c, OWNER, "proactive")[0]                           # 2 × 1.8 = 3.6 → 3 fit


def test_a_plugin_can_close_the_chat_of_who_hurt_her(tmp_path):
    from app.skills import Hook
    eng, _ = make(tmp_path)
    c = octx(eng)
    eng.reg.hooks.setdefault("initiate_block", []).append(
        Hook("initiate_block", lambda ctx, chat, reason: "hurt by them" if chat == GUEST else None, 100, "x.y"))
    assert S.can_initiate(c, GUEST, "reach_out") == (False, "hurt by them")
    assert S.can_initiate(c, GUEST, "complain")[0] and S.can_initiate(c, GUEST, "attitude")[0]   # complaint / showdown go
    assert S.can_initiate(c, OWNER, "reach_out")[0]


# --- every initiator asks the gate (a fake gate that refuses and writes down who asked) ---------------------------
def _gate(monkeypatch):
    asked = []
    monkeypatch.setattr(S, "can_initiate", lambda ctx, chat, reason="": (asked.append((chat, reason)) or (False, "test")))
    return asked


def _said(eng):
    said = []

    async def say(chat_id, prompt, role="chat", label="", **kw):
        said.append(prompt)
        return ["ок"]
    eng.service_turn = say
    return said


async def test_nudge_asks_the_gate(tmp_path, monkeypatch):
    from core.life import nudge
    eng, _ = make(tmp_path)
    eng.db.add_message(OWNER, "in", "привет", ts=time.time() - 400)
    eng.db.add_message(OWNER, "out", "ты где был?", ts=time.time() - 300)
    said, asked = _said(eng), _gate(monkeypatch)
    await nudge.nudge(octx(eng))
    assert asked == [(OWNER, "nudge")] and said == []


async def test_busy_reply_asks_the_gate(tmp_path, monkeypatch):
    from core.life import busy
    eng, _ = make(tmp_path)
    eng.db.set("busy", {"pending": True, "until": 0, "nextReplyAt": 0, "held": [{"id": 3, "ts": time.time()}]})
    said, asked = _said(eng), _gate(monkeypatch)
    await busy.busy_pending(octx(eng))
    assert asked == [(OWNER, "busy")] and said == []


async def test_back_later_asks_the_gate(tmp_path, monkeypatch):
    from core.life import back_later
    eng, _ = make(tmp_path)
    monkeypatch.setattr(back_later, "promise", lambda ctx, view: {"ts": time.time() - 7200, "due": time.time() - 3600, "text": "потом"})
    monkeypatch.setattr(back_later, "cfg", lambda ctx: {"graceMin": 5, "holdMin": 30})
    said, asked = _said(eng), _gate(monkeypatch)
    assert await back_later.check(octx(eng)) is True
    assert asked == [(OWNER, "back_later")] and said == []


async def test_proactive_asks_the_gate(tmp_path, monkeypatch):
    from core.life import proactive
    eng, _ = make(tmp_path)
    monkeypatch.setattr("random.random", lambda: 0.0)
    eng.db.set("proactive", {"day": S.day(S.his_tz(octx(eng))), "mood": "обычный", "k": 1, "sent": 0, "last": 0, "slot": 0})
    said, asked = _said(eng), _gate(monkeypatch)
    await proactive.proactive(octx(eng))
    assert asked == [(OWNER, "proactive")] and said == []


async def test_snitch_asks_the_gate(tmp_path, monkeypatch):
    from core.people import guests
    eng, _ = make(tmp_path)
    eng.db.add_message(GUEST, "in", "привет, это про тебя", sender_id=GUEST, ts=time.time() - 60)
    eng.db.set("snitch:due", {str(GUEST): time.time() - 1})
    said, asked = _said(eng), _gate(monkeypatch)
    await guests.snitch(octx(eng))
    assert asked == [(OWNER, "snitch")] and said == []


async def test_group_share_asks_the_gate(tmp_path, monkeypatch):
    from core.life import group_share
    from tests.test_skills import GROUP
    eng, _ = make(tmp_path, extra={"behavior": {"groupShare": {"chancePerHour": 4}}})
    eng.db.add_message(GROUP, "in", "болтаем", sender_id=GUEST, ts=time.time() - 600)
    monkeypatch.setattr("random.random", lambda: 0.0)
    said, asked = _said(eng), _gate(monkeypatch)
    await group_share.group_share(octx(eng))
    assert asked == [(GROUP, "group_share")] and said == []


async def test_tease_asks_the_gate(tmp_path, monkeypatch):
    from core.life import presence
    eng, ch = make(tmp_path, extra={"behavior": {"tease": ["ну?"], "teaseChance": 1.0}})
    ch.typing_since = lambda uid: time.time() - 120 if uid == OWNER else None
    monkeypatch.setattr("random.random", lambda: 0.0)
    asked = _gate(monkeypatch)
    await presence.tease(octx(eng))
    assert asked == [(OWNER, "tease")] and ch.sent == []


async def test_reach_out_asks_the_gate(tmp_path, monkeypatch):
    from core.life import reach_out
    eng, ch = make(tmp_path, extra={"behavior": {"reachOut": {"enabled": True, "chancePerHour": 4}}})
    eng.db.add_message(GUEST, "in", "давно", sender_id=GUEST, ts=time.time() - 30 * 86400)
    eng.db.add_message(GUEST, "out", "ага", ts=time.time() - 30 * 86400 + 5)
    eng.db.add_message(GUEST, "in", "ещё", sender_id=GUEST, ts=time.time() - 29 * 86400)
    monkeypatch.setattr("random.random", lambda: 0.0)
    said, asked = _said(eng), _gate(monkeypatch)
    await reach_out.reach_out_tick(octx(eng))
    assert asked == [(GUEST, "reach_out")] and said == []
