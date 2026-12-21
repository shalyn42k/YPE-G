"""Отношение к людям (plugins/attitude): кто задел / был хорош — помнит в любом чате, жалуется владельцу; один телефон."""
import asyncio
import json
import sys
import time

from app.engine import Ctx, Phone
from tests.test_skills import GROUP, GUEST, OWNER, STRANGER, make, msg

ON = {"plugins": {"enabled": ["attitude"]}}


def _at(eng):
    return sys.modules[[h.module for h in eng.reg.hooks_for("notes") if h.module.endswith("attitude.attitude")][0]]


def _judge(monkeypatch, at, events):
    seen = []

    async def ask(ctx, system, user, **kw):
        seen.append(user)
        return json.dumps({"events": [{"target": "you", **e} for e in events]}, ensure_ascii=False)
    monkeypatch.setattr(at, "ask", ask)
    return seen


async def _mock_say(eng):
    said = []

    async def service_turn(chat_id, prompt, role="chat", label=""):
        said.append((chat_id, prompt))
        return ["ок"]
    eng.service_turn = service_turn
    return said


async def test_mocked_in_group_then_compliment_in_dm(tmp_path, monkeypatch):
    eng, _ = make(tmp_path, extra=ON)
    at = _at(eng)
    seen = _judge(monkeypatch, at, [{"id": GUEST, "kind": "насмешка", "hurt": 2, "what": "ржал над ней при всех"},
                                    {"id": 999, "kind": "наезд", "hurt": 3, "what": "чужой id — не из этого чата"}])
    m = msg(GROUP, "ахаха она реально тупой бот", sender=GUEST, mid=5, mentioned=True)
    c = Ctx(eng, GROUP, "group", GUEST, [m])
    for h in eng.reg.hooks_for("incoming"):
        if h.module.endswith("attitude.attitude"):
            h.func(c, m)
    eng.db.add_message(GROUP, "in", m.text, tg_id=5, sender_id=GUEST)
    st = eng.db.get("attitude")
    st["queue"] = {k: 0 for k in st["queue"]}                     # срок проверки уже настал
    eng.db.set("attitude", st)
    said = await _mock_say(eng)
    await at.attitude_tick(Ctx(eng, OWNER, "owner", OWNER, []))
    assert "тупой бот" in seen[0] and f"[id {GUEST}]" in seen[0]
    people = eng.db.get("attitude")["people"]
    assert list(people) == [str(GUEST)] and people[str(GUEST)]["events"][0]["kind"] == "насмешка"   # чужой id отброшен
    assert "насмешка in the group" in (tmp_path / "persona" / "memory" / "друзья.md").read_text()
    # личка с обидчиком: персона помнит, что было в группе, — даже через час
    note = at.attitude_note(Ctx(eng, GUEST, "guest", GUEST, [msg(GUEST, "ты крутая", mid=9)]), "")
    assert "hurt by them badly" in note and "ржал над ней при всех" in note and "in the group «чат»" in note
    # задели в группе → решение персоны (модель не ответила — по умолчанию жалоба) → жалоба владельцу, вы не болтаете
    st = eng.db.get("attitude")
    st["act"][0]["due"] = time.time() - 1
    eng.db.set("attitude", st)
    await at.attitude_tick(Ctx(eng, OWNER, "owner", OWNER, []))
    assert said and said[0][0] == OWNER and "ржал над ней при всех" in said[0][1] and "NO_REPLY" in said[0][1]
    await at.complain(Ctx(eng, OWNER, "owner", OWNER, []))
    assert len(said) == 1                                         # уже рассказано — второй раз жалобы нет


async def test_owner_chatting_hears_it_in_conversation(tmp_path):
    eng, _ = make(tmp_path, extra=ON)
    at = _at(eng)
    said = await _mock_say(eng)
    c = Ctx(eng, OWNER, "owner", OWNER, [])
    at.record(c, GUEST, [{"id": GUEST, "kind": "наезд", "hurt": 3, "what": "назвал её дурой"}])
    st = eng.db.get("attitude")
    st["complain"][0]["due"] = time.time() - 1
    eng.db.set("attitude", st)
    eng.db.add_message(OWNER, "in", "привет", tg_id=1, sender_id=OWNER)        # вы сейчас болтаете
    await at.complain(c)
    assert said == []
    note = at.attitude_note(Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "как ты")]), "")
    assert "назвал её дурой" in note and "have not told the owner yet" in note
    ctx_note = Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "как ты")])
    at.attitude_note(ctx_note, "")
    at.complaint_told(ctx_note, {"sent": ["ок"]})                 # ход отправил — жалоба рассказана
    assert at.owner_pending(c) == []                              # рассказывается один раз


def test_hurt_cools_down_and_apology(tmp_path):
    eng, _ = make(tmp_path, extra=ON)
    at = _at(eng)
    c = Ctx(eng, OWNER, "owner", OWNER, [])
    at.record(c, GROUP, [{"id": GUEST, "kind": "насмешка", "hurt": 2, "what": "x"}])
    assert at.hurt_now(c, GUEST) == 2.0
    assert at.hurt_now(c, GUEST, now=time.time() + 2 * 86400) == 1.0          # за decayDays — вдвое
    at.record(c, GUEST, [{"id": GUEST, "kind": "извинение", "hurt": 3, "what": "извинился"}])
    assert at.hurt_now(c, GUEST) == 1.0
    assert at.parse('{"events": [{"id": 1, "kind": "похвала", "hurt": 1}, {"id": 1, "kind": "комплимент", "hurt": 3, "target": "you"}]}',
                    {1}) == [{"id": 1, "kind": "комплимент", "hurt": 0, "what": ""}]


def test_off_means_silent(tmp_path):
    eng, _ = make(tmp_path)                                       # плагин не включён
    assert not [h for h in eng.reg.hooks_for("notes") if h.module.endswith("attitude.attitude")]


def test_mood_sees_groups_about_her(tmp_path):
    eng, _ = make(tmp_path, extra={"persona": {"name": "Мей"}})
    from core.life import mood
    c = Ctx(eng, OWNER, "owner", OWNER, [])
    t0 = time.time() - 60
    eng.db.add_message(GROUP, "out", "всем привет", tg_id=7)
    eng.db.add_message(-600, "in", "мей опять тупит", tg_id=3, sender_id=GUEST)
    eng.db.add_message(GROUP, "in", "ахах", tg_id=8, sender_id=GUEST, reply_to=7)
    eng.db.add_message(-700, "in", "просто болтаем", tg_id=7, sender_id=GUEST, reply_to=7)   # чужой чат, тот же id
    assert mood.about_her_groups(c, t0) == {-600, GROUP}


async def test_one_phone_owner_first():
    p, order = Phone(), []

    async def chat(name, owner, hold):
        async with p.hold(owner=owner):
            order.append(name)
            await asyncio.sleep(hold)
    first = asyncio.create_task(chat("гость1", False, 0.05))
    await asyncio.sleep(0.01)
    rest = [asyncio.create_task(chat("гость2", False, 0)), asyncio.create_task(chat("он", True, 0))]
    await asyncio.gather(first, *rest)
    assert order == ["гость1", "он", "гость2"]                    # печатает в одном чате; личка владельца — вне очереди


async def _decide(monkeypatch, at, do):
    async def ask(ctx, system, user, **kw):
        return json.dumps({"do": do, "why": "x"})
    monkeypatch.setattr(at, "ask", ask)


async def test_group_hurt_she_moves_it_to_dm(tmp_path, monkeypatch):
    eng, _ = make(tmp_path, extra=ON)
    at = _at(eng)
    said = await _mock_say(eng)
    c = Ctx(eng, OWNER, "owner", OWNER, [])
    eng.db.add_message(GUEST, "in", "привет", tg_id=1, sender_id=GUEST)       # в личке уже знакомы
    eng.db.add_message(GROUP, "in", "она тупая", tg_id=2, sender_id=GUEST)
    at.record(c, GROUP, [{"id": GUEST, "kind": "насмешка", "hurt": 3, "what": "назвал тупой при всех"}])
    st = eng.db.get("attitude")
    st["act"][0]["due"] = time.time() - 1
    eng.db.set("attitude", st)
    await _decide(monkeypatch, at, "group_dm")
    await at.attitude_tick(c)
    assert said[0][0] == GROUP and "in private" in said[0][1]                   # «давай в лс» — в той же группе
    st = eng.db.get("attitude")
    st["dm_after"][0]["due"] = time.time() - 1
    eng.db.set("attitude", st)
    await at.attitude_tick(c)
    assert said[1][0] == GUEST and "do not repeat" in said[1][1] and "«ок»" in said[1][1]
    assert all(ch != OWNER for ch, _ in said)                                # владельцу по своей инициативе не пишет — разобрано
    note = at.attitude_note(Ctx(eng, OWNER, "owner", OWNER, [msg(OWNER, "как ты")]), "")
    assert "handled it yourself" in note                                         # но в разговоре с обидчиком помнит
    # второй раз тому же за confrontGapH — уже не напрямую, а жалобой владельцу
    at.record(c, GROUP, [{"id": GUEST, "kind": "наезд", "hurt": 3, "what": "опять"}])
    st = eng.db.get("attitude")
    st["act"][0]["due"] = time.time() - 1
    eng.db.set("attitude", st)
    await at.attitude_tick(c)
    assert said[-1][0] == OWNER


def test_group_lines_show_who_it_is_for(tmp_path):
    from app.render import row_line
    eng, _ = make(tmp_path, extra={"people": {"guests": {str(GUEST): {"name": "Ваня (@vanya)"}}}})
    db = eng.db
    db.add_message(GROUP, "out", "а меня в гит не выложишь", tg_id=10)
    db.add_message(GROUP, "in", "@vanya у тебя есть бот на гите?", tg_id=11, sender_id=OWNER)
    db.add_message(GROUP, "in", "и че тебе ещё надо", tg_id=12, sender_id=OWNER, reply_to=11)
    db.add_message(GROUP, "in", "сделать бекапы?", tg_id=13, sender_id=OWNER)
    db.add_message(GROUP, "in", "ты там в приватном", tg_id=14, sender_id=OWNER, reply_to=10)
    rows = {r["tg_id"]: row_line(db, eng.cfg, r) for r in db.recent_messages(GROUP, 10)}
    assert "→ Ваня" in rows[11] and "→ Ваня" in rows[12] and "→ probably Ваня" in rows[13]
    assert "→ you" in rows[14] and "→" not in rows[10]


async def test_no_complaint_while_his_chat_paused_and_judge_sees_replies(tmp_path, monkeypatch):
    eng, _ = make(tmp_path, extra=ON)
    at = _at(eng)
    said = await _mock_say(eng)
    c = Ctx(eng, OWNER, "owner", OWNER, [])
    at.record(c, GUEST, [{"id": GUEST, "kind": "наезд", "hurt": 3, "what": "x"}])
    st = eng.db.get("attitude")
    st["complain"][0]["due"] = time.time() - 1
    eng.db.set("attitude", st)
    eng.db.set(f"pause:{OWNER}", True)                                       # тренажёр держит личку владельца
    await at.complain(c)
    assert said == []
    eng.db.delete(f"pause:{OWNER}")
    await at.complain(c)
    assert said and said[0][0] == OWNER
    eng.db.add_message(GROUP, "out", "привет всем", tg_id=1)
    eng.db.add_message(GROUP, "in", "ну и бот", tg_id=2, sender_id=GUEST, reply_to=1)
    eng.db.add_message(GROUP, "in", "моя её поумнее", tg_id=3, sender_id=STRANGER)
    text, ids = at._lines(c, GROUP, 0)
    assert "→ you: ну и бот" in text and "→" not in text.split("\n")[-1]


async def test_memory_writers_see_who_its_for(tmp_path, monkeypatch):
    """Дневник и записная книжка видят «→ кому» в группах и правило «её — не обязательно про тебя»."""
    from app.llm.base import ChatResult
    eng, _ = make(tmp_path, [ChatResult('{"entries": []}', [], "x:y"), ChatResult('{"group": "", "people": {}}', [], "x:y")],
                  extra={"people": {"guests": {str(GUEST): {"name": "Ваня (@vanya)"}}}})
    db = eng.db
    t = time.time() - 3600
    db.add_message(GROUP, "in", "@vanya как твой бот?", tg_id=1, sender_id=OWNER, ts=t)
    db.add_message(GROUP, "in", "соединил её со всеми ботами", tg_id=2, sender_id=GUEST, reply_to=1, ts=t + 5)
    db.add_message(GROUP, "in", "буду поднимать ей iq", tg_id=3, sender_id=GUEST, ts=t + 9)
    from core.life import journal
    from core.people import notes
    await journal.journal_tick(Ctx(eng, OWNER, "owner", OWNER, []))
    req = eng.llm.reqs[-1]
    body = req.messages[-1]["content"]
    assert "→" in body and "someone else's bot" in req.system
    await notes.people_nightly(Ctx(eng, OWNER, "owner", OWNER, []))
    req = eng.llm.reqs[-1]
    assert "(id " in req.messages[-1]["content"] and "→" in req.messages[-1]["content"] and "someone else's bot" in req.system


async def test_one_joke_no_dm_showdown_and_honest_complaint(tmp_path, monkeypatch):
    """Разовый подкол (задело на 2) — в личку разбираться не идёт; первое сообщение в личке — от персоны, в жалобе это видно."""
    eng, _ = make(tmp_path, extra=ON)
    at = _at(eng)
    said = await _mock_say(eng)
    c = Ctx(eng, OWNER, "owner", OWNER, [])
    eng.db.add_message(GUEST, "out", "слушай то что ты в группе написал было лишнее", tg_id=1, ts=time.time() - 60)
    eng.db.add_message(GUEST, "in", "молчи", tg_id=2, sender_id=GUEST, ts=time.time() - 30)
    at.record(c, GROUP, [{"id": GUEST, "kind": "наезд", "hurt": 2, "what": "пошутил про плеть"}])
    st = eng.db.get("attitude")
    st["act"][0]["due"] = time.time() - 1
    eng.db.set("attitude", st)
    await _decide(monkeypatch, at, "dm")
    await at.attitude_tick(c)
    assert not any(ch == GUEST for ch, _ in said)                           # разовый подкол — не в личку
    assert at.strong(c, {"id": GUEST, "hurt": 3})
    at.record(c, GUEST, [{"id": GUEST, "kind": "наезд", "hurt": 3, "what": "оскорбил в личке"}])
    st = eng.db.get("attitude")
    for x in st.get("complain", []):
        x["due"] = time.time() - 1
    eng.db.set("attitude", st)
    lines = at.owner_pending(c)
    assert any("you started the private chat" in x and "было лишнее" in x for x in lines), lines


def test_third_person_words_are_whole_words_and_genderless_by_default(tmp_path):
    """По умолчанию — только слова без рода (account.thirdPerson в DEFAULTS), целыми словами; местоимения — из persona.json."""
    eng, _ = make(tmp_path, extra=ON)
    at = _at(eng)
    c = Ctx(eng, GROUP, "group", GUEST, [])
    about = lambda t: at.about_her(c, msg(GROUP, t, sender=GUEST, mid=7))
    assert about("эта нейронка опять тупит") and about("ну и бот")
    assert not about("fresh air today") and not about("она опять молчит")
    eng.cfg.data["account"] = {"thirdPerson": ["она"]}
    assert about("она опять молчит")
