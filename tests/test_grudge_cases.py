"""Плагин «обид» (plugins/attitude + core/life/grudge): граничные случаи и найденные ошибки.

Обычные тесты — текущее правильное поведение. `xfail(strict=True)` — найденная ошибка: починка переворачивает тест
(strict — упадёт, пока xfail не снят). Имена — выдуманные: обидчик Bob, владелец Owner, персона Pat.
"""
import json
import re
import time

from app.db import DB
from app.engine import Ctx
from app.llm.base import ChatResult
from tests.test_attitude import _at, _decide, _judge, _mock_say
from tests.test_skills import GROUP, GUEST, OPEN, OWNER, _nightly_reply, make, msg, octx
from tests.test_turn2 import V2, thought

DAY = 86400


def mk(tmp_path, script=(), ignore=None, extra=None):
    """Рабочий движок: персона Pat, владелец Owner, гость Bob, группа Club; плагин attitude включён."""
    plugins = {"enabled": ["attitude"]}
    if ignore:
        plugins["attitude"] = {"ignore": ignore}
    ex = {"persona": {"name": "Pat"}, "owner": {"name": "Owner"}, **OPEN,
          "people": {"open": True, "guests": {str(GUEST): {"name": "Bob"}}, "groups": {str(GROUP): {"name": "Club"}}},
          "plugins": plugins}
    for k, v in (extra or {}).items():
        ex[k] = {**ex.get(k, {}), **v} if isinstance(v, dict) else v
    eng, ch = make(tmp_path, list(script), extra=ex)
    (tmp_path / "persona" / "SOUL.md").write_text("You are Pat.")
    return eng, ch


def _incoming(eng, c, m):
    for h in eng.reg.hooks_for("incoming"):
        if h.module.endswith("attitude.attitude"):
            h.func(c, m)


def _edit(eng, key, fn):
    st = eng.db.get(key) or {}
    fn(st)
    eng.db.set(key, st)


def _events(eng, uid=GUEST):
    return ((eng.db.get("attitude") or {}).get("people") or {}).get(str(uid), {}).get("events", [])


def _age_events(eng, days, uid=GUEST):
    _edit(eng, "attitude", lambda st: [e.update(ts=e["ts"] - days * DAY) for e in st["people"][str(uid)]["events"]])


def _episode(eng, uid, out_ago, group=GROUP, text="are you there?"):
    """Её сообщение в личке без ответа (out_ago секунд назад) и свежее сообщение uid в группе."""
    now = time.time()
    eng.db.add_message(uid, "out", text, ts=now - out_ago)
    eng.db.add_message(group, "in", "lunch?", tg_id=int(now) % 100000, sender_id=uid, ts=now - 60)


# --- работает сейчас -------------------------------------------------------------------------------------------
async def test_owner_jokes_not_recorded_against_owner(tmp_path, monkeypatch):
    eng, _ = mk(tmp_path)
    at = _at(eng)
    m = msg(GROUP, "Pat is a silly bot lol", sender=OWNER, mid=5, mentioned=True)
    c = Ctx(eng, GROUP, "trusted", OWNER, [m])
    _incoming(eng, c, m)
    assert not (eng.db.get("attitude") or {}).get("queue")                    # слова владельца чат в очередь не ставят
    # очередь могла встать из-за Bob; судья всё равно называет владельца — событие отбрасывается
    eng.db.add_message(GROUP, "in", m.text, tg_id=5, sender_id=OWNER)
    eng.db.add_message(GROUP, "in", "ha, Pat", tg_id=6, sender_id=GUEST)
    eng.db.set("attitude", {"queue": {str(GROUP): 0}})
    seen = _judge(monkeypatch, at, [{"id": OWNER, "kind": "наезд", "hurt": 3, "what": "joked about her"}])
    await _mock_say(eng)
    await at.attitude_tick(octx(eng))
    assert seen and "(the persona's owner)" in seen[0] and f"[id {OWNER}]" not in seen[0]
    assert (eng.db.get("attitude") or {}).get("people") in (None, {})
    assert at.hurt_now(octx(eng), OWNER) == 0 and at.reach_weight(octx(eng), OWNER) == 1


def test_reach_out_weight_zero_for_offender_then_recovers(tmp_path):
    eng, _ = mk(tmp_path)
    at = _at(eng)
    c = octx(eng)
    at.record(c, GROUP, [{"id": GUEST, "kind": "наезд", "hurt": 3, "what": "rude"}])
    assert at.reach_weight(c, GUEST) == 0
    _age_events(eng, 1)
    assert at.reach_weight(c, GUEST) == 0                                      # 3 · 0.5^0.5 ≈ 2.1
    _age_events(eng, 4)                                                        # всего 5 дней, decayDays = 2: ≈ 0.5
    assert at.hurt_now(c, GUEST) < 1 and at.reach_weight(c, GUEST) == 1


async def test_grudge_once_per_episode_and_cooldown(tmp_path, monkeypatch):
    eng, _ = mk(tmp_path, ignore={"settleSec": 0, "groupChance": 1.0})
    from core.life import grudge
    monkeypatch.setattr("random.random", lambda: 0.0)
    now = time.time()
    eng.db.add_message(OWNER, "out", "where are you?", ts=now - 4 * 3600)
    m = msg(GROUP, "lunch?", sender=OWNER, mid=60)
    eng.db.add_message(GROUP, "in", m.text, tg_id=60, sender_id=OWNER, ts=now - 60)

    async def hit():
        c = Ctx(eng, GROUP, "trusted", OWNER, [m])
        await grudge.grudge_in_group(c, [m])
        return bool(c.report.get("grudge"))
    assert await hit()
    assert not await hit()                                                     # тот же эпизод — второй раз нет
    eng.db.add_message(OWNER, "out", "still there?", ts=now - 3.5 * 3600)      # новый эпизод, но cooldownH (24 ч) не вышел
    assert not await hit()
    _edit(eng, "grudge", lambda st: st[str(OWNER)].update(t_group=now - 25 * 3600))
    assert await hit()                                                         # прошло больше суток — снова можно


async def test_complain_waits_10min_silence(tmp_path):
    eng, _ = mk(tmp_path)
    at = _at(eng)
    said = await _mock_say(eng)
    c = octx(eng)
    at.record(c, GUEST, [{"id": GUEST, "kind": "наезд", "hurt": 3, "what": "rude"}])
    _edit(eng, "attitude", lambda st: st["complain"][0].update(due=time.time() - 1))
    eng.db.add_message(OWNER, "in", "hi", tg_id=1, sender_id=OWNER, ts=time.time() - 599)       # 9:59 назад
    await at.complain(c)
    assert said == []
    eng.db.conn.execute("UPDATE messages SET ts=? WHERE chat_id=? AND direction='in'", (time.time() - 601, OWNER))   # 10:01
    await at.complain(c)
    assert said and said[0][0] == OWNER


async def test_state_survives_restart(tmp_path, monkeypatch):
    eng, _ = mk(tmp_path)
    at = _at(eng)
    c = octx(eng)
    m = msg(GROUP, "Pat is dumb", sender=GUEST, mid=5, mentioned=True)
    eng.db.add_message(GROUP, "in", m.text, tg_id=5, sender_id=GUEST)
    _incoming(eng, Ctx(eng, GROUP, "group", GUEST, [m]), m)                    # очередь проверки
    at.record(c, GUEST, [{"id": GUEST, "kind": "наезд", "hurt": 3, "what": "dm insult"}])        # жалоба
    at.record(c, GROUP, [{"id": GUEST, "kind": "насмешка", "hurt": 3, "what": "group mockery"}])  # решение
    before = eng.db.get("attitude")
    assert before["queue"] and before["complain"] and before["act"]
    eng.db.close()
    eng.db = DB(tmp_path / "e.db")                                             # «перезапуск»: та же база, новый процесс
    c = octx(eng)
    assert eng.db.get("attitude") == before
    seen = _judge(monkeypatch, at, [])
    said = await _mock_say(eng)
    await _decide(monkeypatch, at, "owner")
    monkeypatch.setattr(at, "ask", _both(seen, at))
    _edit(eng, "attitude", lambda st: ([st["queue"].update({k: 0 for k in st["queue"]}),
                                        [x.update(due=time.time() - 1) for x in st["act"] + st["complain"]]]))
    await at.attitude_tick(c)
    assert any("Pat is dumb" in s for s in seen)                               # очередь дожила и проверилась
    assert said and said[0][0] == OWNER and "dm insult" in said[0][1] and "group mockery" in said[0][1]


def _both(seen, at):
    """Судья (JSON событий) и выбор действия (JSON do) — одним фейком по тексту запроса."""
    async def ask(ctx, system, user, **kw):
        if "events" in system:
            seen.append(user)
            return '{"events": []}'
        return '{"do": "owner", "why": "x"}'
    return ask


def test_grudge_minH_boundary(tmp_path):
    eng, _ = mk(tmp_path)
    from core.life import grudge
    now = time.time()
    eng.db.add_message(GUEST, "out", "hey, you there?", ts=now - (3 * 3600 - 60))        # 2:59
    eng.db.add_message(GROUP, "in", "lunch?", tg_id=1, sender_id=GUEST, ts=now - 30)
    assert grudge.ignoring(octx(eng), GUEST) is None
    eng.db.conn.execute("UPDATE messages SET ts=? WHERE chat_id=? AND direction='out'", (now - (3 * 3600 + 60), GUEST))   # 3:01
    ig = grudge.ignoring(octx(eng), GUEST)
    assert ig and ig["group"] == GROUP and ig["hours"] > 3


def test_complainAt_boundary(tmp_path):
    eng, _ = mk(tmp_path)
    at = _at(eng)
    c = octx(eng)
    at.record(c, GROUP, [{"id": GUEST, "kind": "насмешка", "hurt": 1, "what": "light jab"}])
    at.record(c, GUEST, [{"id": GUEST, "kind": "наезд", "hurt": 1, "what": "light jab in private"}])
    st = eng.db.get("attitude")
    assert not st.get("act") and not st.get("complain")                        # hurt 1 < complainAt 2
    at.record(c, GROUP, [{"id": GUEST, "kind": "насмешка", "hurt": 2, "what": "hurtful"}])
    at.record(c, GUEST, [{"id": GUEST, "kind": "наезд", "hurt": 2, "what": "hurtful in private"}])
    st = eng.db.get("attitude")
    assert len(st["act"]) == 1 and len(st["complain"]) == 1                    # группа — решение, личка — жалоба


# --- найденные ошибки ------------------------------------------------------------------------------------------
async def test_hurt_zero_bad_event_not_stored(tmp_path, monkeypatch):
    eng, _ = mk(tmp_path)
    at = _at(eng)
    eng.db.add_message(GROUP, "in", "Pat, you are a funny bot", tg_id=5, sender_id=GUEST)
    eng.db.set("attitude", {"queue": {str(GROUP): 0}})
    _judge(monkeypatch, at, [{"id": GUEST, "kind": "насмешка", "hurt": 0, "what": "friendly jab"}])
    await _mock_say(eng)
    await at.attitude_tick(octx(eng))
    assert _events(eng) == []
    assert at.facts_about(octx(eng), GUEST) is None


def test_apology_after_many_events_meaningfully_lowers_hurt(tmp_path):
    eng, _ = mk(tmp_path)
    at = _at(eng)
    c = octx(eng)
    for _ in range(5):
        at.record(c, GROUP, [{"id": GUEST, "kind": "наезд", "hurt": 2, "what": "rude"}])
    before = at.hurt_now(c, GUEST)
    at.record(c, GUEST, [{"id": GUEST, "kind": "извинение", "hurt": 0, "what": "apologised"}])
    assert at.hurt_now(c, GUEST) <= before / 2


def test_hurt_now_capped(tmp_path):
    eng, _ = mk(tmp_path)
    at = _at(eng)
    c = octx(eng)
    for _ in range(5):
        at.record(c, GROUP, [{"id": GUEST, "kind": "наезд", "hurt": 2, "what": "rude"}])
    assert at.hurt_now(c, GUEST) <= 3


async def test_complaint_dropped_after_apology(tmp_path):
    eng, _ = mk(tmp_path)
    at = _at(eng)
    said = await _mock_say(eng)
    c = octx(eng)
    at.record(c, GUEST, [{"id": GUEST, "kind": "наезд", "hurt": 3, "what": "rude"}])
    at.record(c, GUEST, [{"id": GUEST, "kind": "извинение", "hurt": 0, "what": "apologised"}])
    _edit(eng, "attitude", lambda st: [x.update(due=time.time() - 1) for x in st["complain"]])
    await at.complain(c)
    assert said == []


def test_owner_pending_drops_stale_before_telling(tmp_path):
    eng, _ = mk(tmp_path)
    at = _at(eng)
    c = octx(eng)
    at.record(c, GUEST, [{"id": GUEST, "kind": "наезд", "hurt": 3, "what": "stale insult"}])
    at.record(c, GUEST, [{"id": GUEST, "kind": "наезд", "hurt": 3, "what": "fresh insult"}])
    _edit(eng, "attitude", lambda st: (st["complain"][0].update(due=time.time() - 4 * DAY),
                                       st["complain"][1].update(due=time.time() - 3600)))
    lines = at.owner_pending(c)
    assert len(lines) == 1 and "fresh insult" in lines[0]


async def test_grudge_ignoring_skips_bots(tmp_path):
    from core.life import grudge
    eng, _ = mk(tmp_path, extra={"people": {"bots": [GUEST]}})                 # people.bots — юзербот, канал его не отсёк
    _episode(eng, GUEST, 4 * 3600)
    assert grudge.ignoring(octx(eng), GUEST) is None
    eng2, _ = mk(tmp_path / "b")
    _episode(eng2, GUEST, 4 * 3600)
    assert grudge.ignoring(octx(eng2), GUEST)                                  # без настройки — эпизод есть


async def test_owner_dm_done_only_after_sent(tmp_path, monkeypatch):
    eng, ch = mk(tmp_path, [ChatResult("NO_REPLY", [], "x:y")])
    from core.life import grudge, proactive
    from core.life import state as S
    now = time.time()
    eng.db.add_message(OWNER, "in", "hey", ts=now - 7 * 3600)
    eng.db.add_message(OWNER, "out", "where are you?", ts=now - 4 * 3600)
    eng.db.add_message(GROUP, "in", "lunch?", tg_id=9, sender_id=OWNER, ts=now - 60)
    monkeypatch.setattr("random.random", lambda: 0.0)
    monkeypatch.setattr(S, "quiet_now", lambda ctx: False)
    eng.db.set("proactive", {"day": S.day("Europe/Warsaw"), "mood": "обычный", "k": 1, "sent": 0, "last": 0, "slot": 0})
    assert grudge.owner_dm_reason(octx(eng))                                   # повод есть
    await proactive.proactive(octx(eng))
    assert eng.llm.reqs and not ch.sent                                        # модель позвали, она промолчала
    assert not (eng.db.get("grudge") or {}).get(str(OWNER), {}).get("t_dm")
    assert grudge.owner_dm_reason(octx(eng))                                   # повод остался на следующий раз


async def test_grudge_group_note_survives_rethink(tmp_path, monkeypatch):
    eng, ch = mk(tmp_path, [ChatResult("first draft", [], "x:y"), ChatResult("second draft", [], "x:y")],
                 ignore={"settleSec": 0, "groupChance": 1.0})
    monkeypatch.setattr("random.random", lambda: 0.0)
    now = time.time()
    eng.db.add_message(OWNER, "out", "where are you?", ts=now - 4 * 3600)
    m = msg(GROUP, "lunch?", sender=OWNER, mid=60)
    eng.db.add_message(GROUP, "in", m.text, tg_id=60, sender_id=OWNER, ts=now - 60)
    real, calls = eng.should_rethink, []

    def once(ctx, added):                                                      # собеседник дописал — один раз передумать
        calls.append(1)
        if len(calls) == 1:
            ctx.report["rethink"] = True
            return True
        return real(ctx, added)
    eng.should_rethink = once
    await eng.reply([m])
    assert len(eng.llm.reqs) == 2
    for r in eng.llm.reqs:
        assert "has not answered you in private" in str(r.messages[-1])


async def test_v2_attitude_reaches_say(tmp_path):
    """При hurt ≥ 2 запись уходит в записную книжку (people_note), её пометка идёт в «сказать» через ядро; слабая обида
    (hurt 1) идёт отдельной строкой плагина — см. тест ниже."""
    eng, ch = mk(tmp_path, [thought(), ChatResult("hm, hello", [], "x:y")], extra=V2)
    at = _at(eng)
    at.record(octx(eng), GROUP, [{"id": GUEST, "kind": "наезд", "hurt": 3, "what": "called her stupid"}])
    await eng.reply([msg(GUEST, "hello Pat", mid=3)])
    think, say = eng.llm.reqs
    assert "towards them" in think.messages[0]["content"]                      # сигнал в «подумать» есть
    assert "called her stupid" in str(say.messages) + str(say.system)           # в «сказать» — факт обиды (через записную книжку)


async def test_v2_attitude_reaches_say_below_notebook_threshold(tmp_path):
    eng, ch = mk(tmp_path, [thought(), ChatResult("hm, hello", [], "x:y")], extra=V2)
    at = _at(eng)
    at.record(octx(eng), GROUP, [{"id": GUEST, "kind": "наезд", "hurt": 1, "what": "called her stupid"}])
    await eng.reply([msg(GUEST, "hello Pat", mid=3)])
    think, say = eng.llm.reqs
    assert "hurt by them" in think.messages[0]["content"]                      # в «подумать» сигнал есть
    assert "hurt by them" in str(say.messages) + str(say.system)               # и в «сказать» — строкой say_facts


async def test_v2_grudge_group_no_private_text_and_keeps_rule(tmp_path, monkeypatch):
    eng, ch = mk(tmp_path, [thought(), ChatResult("hm", [], "x:y")], ignore={"settleSec": 0, "groupChance": 1.0}, extra=V2)
    monkeypatch.setattr("random.random", lambda: 0.0)
    now = time.time()
    eng.db.add_message(OWNER, "out", "why so silent about PRIVATE-LINE-42?", ts=now - 4 * 3600)
    m = msg(GROUP, "lunch?", sender=OWNER, mid=60)
    eng.db.add_message(GROUP, "in", m.text, tg_id=60, sender_id=OWNER, ts=now - 60)
    await eng.reply([m])
    assert len(eng.llm.reqs) == 2 and "has not answered you in private" in eng.llm.reqs[0].messages[0]["content"]   # эпизод дошёл
    blob = " ".join(str(r.system) + str(r.messages) for r in eng.llm.reqs)
    assert "PRIVATE-LINE-42" not in blob
    assert re.search(r"private[^.]*retell|retell[^.]*private", blob)           # правило «не пересказывай личку» осталось


async def test_owner_dm_knows_offender_history(tmp_path):
    eng, _ = mk(tmp_path)
    at = _at(eng)
    said = await _mock_say(eng)
    c = octx(eng)
    at.record(c, GROUP, [{"id": GUEST, "kind": "насмешка", "hurt": 2, "what": "mocked her code"}])
    _age_events(eng, 1)
    at.record(c, GUEST, [{"id": GUEST, "kind": "наезд", "hurt": 3, "what": "insulted her in private"}])
    _edit(eng, "attitude", lambda st: [x.update(due=time.time() - 1) for x in st["complain"]])
    await at.complain(c)
    assert said and "insulted her in private" in said[0][1]
    assert "mocked her code" in said[0][1]


async def test_grudge_log_cleared_without_relationship(tmp_path):
    eng, _ = mk(tmp_path, [_nightly_reply()], extra={"plugins": {"enabled": []}})   # ни relationship, ни attitude
    from core.life import grudge, nightly
    _episode(eng, OWNER, 4 * 3600)
    await grudge.grudge_watch(octx(eng))
    assert len(eng.db.get("grudge:log")) == 1
    await nightly.nightly_memory(octx(eng))
    assert eng.db.get("grudge:log") == []


# --- сценарий ---------------------------------------------------------------------------------------------------
async def test_scenario_hurt_then_reply_then_reach_out(tmp_path, monkeypatch):
    """Bob задел при всех → пишет ей → в «подумать» обида есть → reach_out его не выбирает → через 5 дней выбирает.
    Часть «обида доходит до „сказать“ в v2» — тесты test_v2_attitude_reaches_say*."""
    eng, ch = mk(tmp_path, [thought(), ChatResult("whatever, hi", [], "x:y"), thought(), ChatResult("hey, long time", [], "x:y")],
                 extra={**V2, "behavior": {"reachOut": {"enabled": True, "chancePerHour": 4, "minGapH": 0}}})
    at = _at(eng)
    from core.life import reach_out
    from core.life import state as S
    monkeypatch.setattr(S, "quiet_now", lambda ctx: False)
    monkeypatch.setattr("random.random", lambda: 0.0)
    c = octx(eng)
    at.record(c, GROUP, [{"id": GUEST, "kind": "наезд", "hurt": 3, "what": "called her stupid in front of everyone"}])
    await eng.reply([msg(GUEST, "hello Pat", mid=3)])
    think = eng.llm.reqs[0]
    assert "towards them" in think.messages[0]["content"] and "called her stupid" in think.messages[0]["content"]
    assert [t for chat, t in ch.sent if chat == GUEST] == ["whatever, hi"]
    # переписка давняя (уже > samePersonGapH), его сообщение последнее — иначе reach_out его и так не рассматривает
    eng.db.conn.execute("DELETE FROM messages WHERE chat_id=?", (GUEST,))
    eng.db.add_message(GUEST, "in", "ok", sender_id=GUEST, ts=time.time() - 3 * DAY)
    ch.sent.clear()
    await reach_out.reach_out_tick(octx(eng))
    assert ch.sent == [] and len(eng.llm.reqs) == 2                            # вес 0: никому не хочется писать
    _age_events(eng, 5)
    _edit(eng, "reach_out", lambda st: st.update(last=0))
    await reach_out.reach_out_tick(octx(eng))
    assert [chat for chat, _ in ch.sent] == [GUEST]                            # обида остыла — снова в списке


# --- спека 26: новое поведение ------------------------------------------------------------------------------------
def test_parse_target_other_and_none_dropped():
    from plugins.attitude import attitude as at
    ev = lambda t: {"id": GUEST, "kind": "наезд", "hurt": 2, "what": "x", **({"target": t} if t else {})}
    got = at.parse(json.dumps({"events": [ev("you"), ev("other"), ev("none"), ev(None)]}), {GUEST})
    assert len(got) == 1                                                       # только явный you; other/none/нет поля — нет


async def test_bot_lines_are_context_and_bot_events_not_recorded(tmp_path):
    eng, _ = mk(tmp_path, extra={"people": {"bots": [GUEST + 1]}})
    at = _at(eng)
    eng.db.add_message(GROUP, "in", "you are slow", tg_id=5, sender_id=GUEST + 1)
    eng.db.add_message(GROUP, "in", "hi Pat", tg_id=6, sender_id=GUEST)
    text, ids = at._lines(octx(eng), GROUP, 0)
    assert "(a bot)" in text and ids == {GUEST}
    at.record(octx(eng), GROUP, [{"id": GUEST + 1, "kind": "наезд", "hurt": 3, "what": "rude"}])
    assert (eng.db.get("attitude") or {}).get("people") in (None, {})


async def test_complaint_dropped_when_owner_wrote_about_offender(tmp_path):
    eng, _ = mk(tmp_path)
    at = _at(eng)
    said = await _mock_say(eng)
    c = octx(eng)
    eng.db.add_message(OWNER, "in", "earlier, unrelated to Bob? no, Bob again", tg_id=0, sender_id=OWNER, ts=time.time() - 3600)
    at.record(c, GUEST, [{"id": GUEST, "kind": "наезд", "hurt": 3, "what": "rude"}])
    _edit(eng, "attitude", lambda st: [x.update(due=time.time() - 1) for x in st["complain"]])
    eng.db.add_message(OWNER, "in", "I talked to Bob already", tg_id=1, sender_id=OWNER, ts=time.time() - 5)
    await at.complain(c)
    assert said == []


def test_owner_dm_mentioning_offender_gets_last_three_events(tmp_path):
    eng, _ = mk(tmp_path)
    at = _at(eng)
    c = octx(eng)
    for i in range(5):
        at.record(c, GROUP, [{"id": GUEST, "kind": "насмешка", "hurt": 1, "what": f"jab number {i}"}])
    ctx = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "what about Bob?", sender=OWNER, mid=3)])
    note = at.attitude_note(ctx, "what about bob?")
    assert "jab number 4" in note and "jab number 2" in note and "jab number 1" not in note


async def test_group_episode_returned_when_turn_sent_nothing(tmp_path, monkeypatch):
    eng, ch = mk(tmp_path, [ChatResult("NO_REPLY", [], "x:y")], ignore={"settleSec": 0, "groupChance": 1.0})
    from core.life import grudge
    monkeypatch.setattr("random.random", lambda: 0.0)
    now = time.time()
    eng.db.add_message(OWNER, "out", "where are you?", ts=now - 4 * 3600)
    m = msg(GROUP, "lunch?", sender=OWNER, mid=60)
    eng.db.add_message(GROUP, "in", m.text, tg_id=60, sender_id=OWNER, ts=now - 60)
    c = Ctx(eng, GROUP, "trusted", OWNER, [m])
    await grudge.grudge_in_group(c, [m])
    assert c.report.get("grudge")
    grudge.grudge_done(c, {"sent": []})                                        # ход промолчал — повод не сгорел
    ig = grudge.ignoring(octx(eng), OWNER)
    assert not grudge._cool(octx(eng), grudge._state(octx(eng), OWNER, ig["ep"]), "group")


def test_hurt_signal_for_say_has_no_quotes(tmp_path):
    eng, _ = mk(tmp_path)
    at = _at(eng)
    at.record(octx(eng), GROUP, [{"id": GUEST, "kind": "наезд", "hurt": 1, "what": "SECRET-WORDS"}])
    ctx = Ctx(eng, GUEST, "guest", GUEST, [msg(GUEST, "hi", mid=3)])
    at.attitude_signal(ctx)
    facts = ctx.report["say_facts"]
    assert len(facts) == 1 and "hurt by them" in facts[0] and "attack" in facts[0] and "SECRET-WORDS" not in facts[0]


async def test_stale_pending_episode_removed_on_read_and_by_housekeeping(tmp_path):
    from core.life import grudge, housekeeping
    eng, _ = mk(tmp_path)
    ig = {"uid": OWNER, "ep": 1, "hours": 4, "her": "x", "group": GROUP, "group_ts": 1}
    old = time.time() - 700
    eng.db.set("grudge:pending", {str(GROUP): {"ig": ig, "ts": old, "prev": {}}})
    c = Ctx(eng, GROUP, "trusted", OWNER, [msg(GROUP, "hi", sender=OWNER, mid=1)])
    assert grudge.episode(c) is None and not eng.db.get("grudge:pending")
    eng.db.set("grudge:pending", {str(GROUP): {"ig": ig, "ts": old, "prev": {}}, "-5": {"ig": ig, "ts": time.time(), "prev": {}}})
    assert housekeeping.prune_state(octx(eng)) == {"grudge:pending": 1}
    assert list(eng.db.get("grudge:pending")) == ["-5"]


# --- ревизия обид (спека 26) -----------------------------------------------------------------------------------
def test_three_apologies_in_a_row_count_once(tmp_path):
    eng, _ = mk(tmp_path)
    at = _at(eng)
    c = octx(eng)
    at.record(c, GROUP, [{"id": GUEST, "kind": "наезд", "hurt": 3, "what": "rude"}])
    before = at.hurt_now(c, GUEST)
    at.record(c, GUEST, [{"id": GUEST, "kind": "извинение", "hurt": 0, "what": "sorry"}])
    once = at.hurt_now(c, GUEST)
    for _ in range(2):
        at.record(c, GUEST, [{"id": GUEST, "kind": "извинение", "hurt": 0, "what": "sorry again"}])
    assert once == round(before / 2, 1) and at.hurt_now(c, GUEST) == once
    at.record(c, GROUP, [{"id": GUEST, "kind": "наезд", "hurt": 2, "what": "rude again"}])      # новое событие — извиняться можно снова
    mid = at.hurt_now(c, GUEST)
    at.record(c, GUEST, [{"id": GUEST, "kind": "извинение", "hurt": 0, "what": "sorry"}])
    assert at.hurt_now(c, GUEST) < mid


def test_hurt_cap_is_a_setting(tmp_path):
    eng, _ = mk(tmp_path, extra={"plugins": {"enabled": ["attitude"], "attitude": {"hurtCap": 1.5}}})
    at = _at(eng)
    c = octx(eng)
    for _ in range(3):
        at.record(c, GROUP, [{"id": GUEST, "kind": "наезд", "hurt": 2, "what": "rude"}])
    assert at.hurt_now(c, GUEST) == 1.5


async def test_v2_owner_mentions_offender_say_gets_history(tmp_path):
    eng, ch = mk(tmp_path, [thought(), ChatResult("hm", [], "x:y")], extra=V2)
    at = _at(eng)
    for i in range(4):
        at.record(octx(eng), GROUP, [{"id": GUEST, "kind": "насмешка", "hurt": 1, "what": f"SECRET-WORDS-{i}"}])
    await eng.reply([msg(OWNER, "what do you think about Bob?", sender=OWNER, mid=3)])
    think, say = eng.llm.reqs
    blob = str(say.messages) + str(say.system)
    line = next(x for x in blob.split("\\n") + [blob] if "the owner mentions them" in x)
    assert "Bob" in line and line.count("mockery") == 3 and "SECRET-WORDS" not in blob


def test_no_grudges_no_say_facts(tmp_path):
    eng, _ = mk(tmp_path)
    at = _at(eng)
    ctx = Ctx(eng, GUEST, "guest", GUEST, [msg(GUEST, "hi", mid=3)])
    assert at.attitude_signal(ctx) is None and ctx.report["say_facts"] == []
    ctx2 = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "what about Bob?", sender=OWNER, mid=4)])
    assert at.attitude_note(ctx2, "what about bob?") is None and at.attitude_signal(ctx2) is None
    assert ctx2.report["say_facts"] == []


def test_dm_grudge_not_in_group_say_facts(tmp_path):
    eng, _ = mk(tmp_path)
    at = _at(eng)
    at.record(octx(eng), GUEST, [{"id": GUEST, "kind": "наезд", "hurt": 3, "what": "insulted her in private"}])   # в личке
    grp = Ctx(eng, GROUP, "guest", GUEST, [msg(GROUP, "hello", sender=GUEST, mid=3)])
    at.attitude_signal(grp)
    assert grp.report["say_facts"] == []
    dm = Ctx(eng, GUEST, "guest", GUEST, [msg(GUEST, "hello", mid=4)])
    at.attitude_signal(dm)
    assert len(dm.report["say_facts"]) == 1
    at.record(octx(eng), GROUP, [{"id": GUEST, "kind": "наезд", "hurt": 3, "what": "rude here"}])               # в этой группе
    grp2 = Ctx(eng, GROUP, "guest", GUEST, [msg(GROUP, "hello", sender=GUEST, mid=5)])
    at.attitude_signal(grp2)
    assert len(grp2.report["say_facts"]) == 1


async def test_complaint_not_marked_told_when_owner_turn_sent_nothing(tmp_path):
    eng, _ = mk(tmp_path)
    at = _at(eng)
    c = octx(eng)
    at.record(c, GUEST, [{"id": GUEST, "kind": "наезд", "hurt": 3, "what": "rude"}])
    _edit(eng, "attitude", lambda st: [x.update(due=time.time() - 1) for x in st["complain"]])
    ctx = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "hi", sender=OWNER, mid=3)])
    assert "rude" in at.attitude_note(ctx, "hi")
    at.complaint_told(ctx, {"sent": []})                                       # NO_REPLY — ничего не ушло
    assert not eng.db.get("attitude")["complain"][0].get("told")
    ctx2 = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "hi", sender=OWNER, mid=4)])
    assert "rude" in at.attitude_note(ctx2, "hi")                              # расскажет позже
    at.complaint_told(ctx2, {"sent": [1]})
    assert eng.db.get("attitude")["complain"][0].get("told")
    assert at.owner_pending(octx(eng)) == []


def _complaint(eng):
    at = _at(eng)
    at.record(octx(eng), GUEST, [{"id": GUEST, "kind": "наезд", "hurt": 3, "what": "rude"}])
    _edit(eng, "attitude", lambda st: [x.update(due=time.time() - 1) for x in st["complain"]])
    return at


def _silent(eng, said):
    async def silent(chat_id, prompt, role="chat", label=""):
        said.append(prompt)
        return []                                                              # ничего не отправлено
    eng.service_turn = silent


async def test_complain_model_no_reply_closes_complaint(tmp_path):
    eng, _ = mk(tmp_path)
    at, said = _complaint(eng), []
    _silent(eng, said)
    await at.complain(octx(eng))                                               # «уже не задело» — осознанный NO_REPLY
    assert said and eng.db.get("attitude")["complain"][0].get("told")


async def test_complain_filtered_or_failed_counts_tries_then_closes(tmp_path):
    eng, _ = mk(tmp_path)
    at, said = _complaint(eng), []

    async def cut(chat_id, prompt, role="chat", label=""):
        said.append(prompt)
        eng.db.event("suppressed", what="lang")                                # фильтр срезал ответ
        return []
    eng.service_turn = cut
    for n in (1, 2):
        _edit(eng, "attitude", lambda st: st.update(last_complain=0))
        await at.complain(octx(eng))
        c = eng.db.get("attitude")["complain"][0]
        assert not c.get("told") and c["tries"] == n                           # не закрыта, попытка посчитана

    async def boom(chat_id, prompt, role="chat", label=""):
        raise RuntimeError("model down")
    eng.service_turn = boom
    _edit(eng, "attitude", lambda st: st.update(last_complain=0))
    await at.complain(octx(eng))
    assert eng.db.get("attitude")["complain"][0].get("told")                   # третья неудача — закрыта
    assert eng.db.get("attitude")["last_complain"] > 0


def test_hurt_settings_bad_type_fall_back_to_default(tmp_path):
    eng, _ = mk(tmp_path, extra={"plugins": {"enabled": ["attitude"], "attitude": {"hurtCap": "x", "hurtSay": None}}})
    at = _at(eng)
    c = at.cfg(octx(eng))
    assert c["hurtCap"] == 3 and c["hurtSay"] == 1


async def test_bot_group_message_gives_no_episode_and_grudge_done_is_quiet(tmp_path, monkeypatch):
    from core.life import grudge
    eng, _ = mk(tmp_path, ignore={"settleSec": 0, "groupChance": 1.0}, extra={"people": {"bots": [OWNER + 7]}})
    monkeypatch.setattr("random.random", lambda: 0.0)
    _episode(eng, OWNER + 7, 4 * 3600)
    m = msg(GROUP, "lunch?", sender=OWNER + 7, mid=61)
    c = Ctx(eng, GROUP, "trusted", OWNER, [m])
    await grudge.grudge_in_group(c, [m])
    assert not c.report.get("grudge") and not eng.db.get("grudge:pending")
    grudge.grudge_done(c, {"sent": []})
    assert not eng.db.get("grudge")


def test_mention_matches_any_name_word_as_whole_word(tmp_path):
    eng, _ = mk(tmp_path, extra={"people": {"open": True, "guests": {str(GUEST): {"name": "Big Bob", "aliases": ["Bo"]}},
                                              "groups": {str(GROUP): {"name": "Club"}}}})
    at = _at(eng)
    c = octx(eng)
    assert at._mentions(c, GUEST, "I told Bob off") and at._mentions(c, GUEST, "Big Bob came")
    assert not at._mentions(c, GUEST, "Bobby came")                            # не префикс
    assert not at._mentions(c, GUEST, "Bo is here")                            # короче 3 знаков — не имя


def test_initiate_blocked_for_offender_dm_only(tmp_path):
    from core.life import state as S
    eng, _ = mk(tmp_path)
    at = _at(eng)
    c = octx(eng)
    at.record(c, GROUP, [{"id": GUEST, "kind": "наезд", "hurt": 2, "what": "rude"}])
    with_hook = lambda reason, chat=GUEST: S._initiate_block(c, chat, S.INITIATE_SKIP.get(reason, set()), reason)
    assert with_hook("proactive") == "hurt by them"                            # реальный can_initiate видит хук
    assert S.can_initiate(c, GUEST, "proactive")[1] in ("hurt by them", "quiet hours", "asleep")
    assert with_hook("complain") != "hurt by them" and with_hook("attitude") != "hurt by them"
    assert at.hurt_block(c, GUEST, "complain") is None and at.hurt_block(c, GUEST, "act") is None
    assert with_hook("proactive", OWNER) != "hurt by them" and with_hook("proactive", GROUP) != "hurt by them"
    assert with_hook("proactive", GUEST + 1) != "hurt by them"                 # другой человек
    _age_events(eng, 10)
    assert with_hook("proactive") != "hurt by them"                            # обида остыла
