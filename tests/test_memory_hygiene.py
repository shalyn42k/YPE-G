"""Спека 25: гигиена памяти — мусор не пишется (дневник, ночная память, близость, записная книжка, план дня);
забыть период и уборка — в tests/test_forget.py. Тексты — выдуманные."""
from __future__ import annotations

import json
import time

from app.llm.base import ChatResult
from tests.test_skills import GUEST, OPEN, OWNER, make, octx

HOUR = 3600


def _entries(chat, *texts):
    return ChatResult(json.dumps({"entries": [{"chat": chat, "text": t, "private": False} for t in texts]}, ensure_ascii=False),
                      [], "x:y")


async def _tick(tmp_path, *texts, eng=None, age=600):
    from core.life import journal
    if eng is None:
        eng, _ = make(tmp_path, [_entries(OWNER, *texts)], extra=OPEN)
    else:
        eng.llm.script.append(_entries(OWNER, *texts))
    eng.db.add_message(OWNER, "in", "привет", sender_id=OWNER, ts=time.time() - age)
    await journal.journal_tick(octx(eng))
    return eng


# --- 1. дневник ---------------------------------------------------------------------------------------------

async def test_journal_long_entry_is_dropped_not_cut(tmp_path):
    from core.life import journal
    long = "Друг рассказал длинную историю про свой день. " * 8          # > 300 знаков
    ok = "Друг спросил про выходные, я ответила, что ещё не решила. " * 4  # < 300, не режется
    assert len(long) > 300 and 200 < len(ok) < 300
    eng = await _tick(tmp_path, long, ok)
    assert [e["text"] for e in journal.entries(octx(eng))] == [ok.strip()]
    assert [json.loads(r["data"])["what"] for r in eng.db.events("suppressed")] == ["journal_long"]


async def test_journal_prompt_says_one_sentence_and_what_not_to_write(tmp_path):
    eng = await _tick(tmp_path, "Друг написал мне")
    sysm = eng.llm.reqs[0].system
    assert "ONE sentence, at most 200 characters" in sysm
    for part in ("sexual or intimate details", "pull requests", "contact data", "claims about the owner", "memes and stickers"):
        assert part in sysm


async def test_journal_strips_leading_author_name(tmp_path):
    from core.life import journal
    eng = await _tick(tmp_path, "Аня: я ответила, что приду", "Друг: просил не опаздывать", "Итог: договорились на пять")
    assert [e["text"] for e in journal.entries(octx(eng))] == [
        "я ответила, что приду", "просил не опаздывать", "Итог: договорились на пять"]     # чужое слово до двоеточия — остаётся


def test_strip_author_matches_names_not_words():
    from core.life.journal import strip_author
    assert strip_author("Bob: hello there", {"bob"}) == "hello there"
    assert strip_author("Bob Marley: hi", {"bob marley"}) == "hi"
    assert strip_author("Bob Marley: hi", {"bob"}) == "Bob Marley: hi"       # другое имя — нет
    assert strip_author("Plans: Bob came", {"bob"}) == "Plans: Bob came"
    assert strip_author("Bob:", {"bob"}) == "Bob:"                           # нечего оставлять


async def test_journal_same_entry_in_6h_is_not_written_twice(tmp_path):
    from app.persona import state_dir
    from core.life import journal
    eng = await _tick(tmp_path, "Друг позвал гулять")
    eng.db.set("journal:cursor", {})
    eng = await _tick(tmp_path, "друг позвал гулять!", eng=eng, age=300)       # то же, другой регистр и знак
    assert len(journal.entries(octx(eng))) == 1
    files = list((state_dir(eng.cfg) / "memory").glob("день-*.md"))
    assert len(files) == 1 and files[0].read_text().count("позвал гулять") == 1
    # состояние стёрто (например, /restart), а файл дня остался — дубль не пишется и по файлу
    eng.db.set("journal", [])
    eng.db.set("journal:cursor", {})
    eng = await _tick(tmp_path, "Друг позвал гулять", eng=eng, age=200)
    assert journal.entries(octx(eng)) == []
    assert any(json.loads(r["data"])["what"] == "journal_dup" for r in eng.db.events("suppressed"))


# --- 2. ночная память ---------------------------------------------------------------------------------------

async def test_nightly_prompt_has_not_to_record_block_and_two_times_rule(tmp_path):
    from core.life import nightly
    eng, _ = make(tmp_path, [ChatResult('{"memory": null, "summary": null}', [], "x:y")], extra=OPEN)
    eng.db.add_message(OWNER, "in", "привет", sender_id=OWNER, ts=time.time() - HOUR)
    await nightly.nightly_memory(octx(eng))
    sysm = eng.llm.reqs[0].system
    assert "sexual or intimate details" in sysm and "work and technical details" in sysm
    assert "at least\ntwice or" in sysm and "one episode is not a rule" in sysm


def _grudge_env(tmp_path, monkeypatch, points=1):
    eng, _ = make(tmp_path, extra=OPEN)
    rel = tmp_path / "persona" / "memory" / "relationship.md"
    rel.write_text("---\nstage: 2\npoints: 10\n---\n- старая строка\n")
    monkeypatch.setattr("core.life.grudge.cfg", lambda ctx: {"points": points, "minH": 3.0})
    return eng, rel


async def test_grudge_one_line_per_day_and_only_real_episodes(tmp_path, monkeypatch):
    from core.life import nightly
    eng, rel = _grudge_env(tmp_path, monkeypatch)
    now = time.time()
    for h in (5, 6):                       # две записи в одни сутки — одна строка, самый долгий эпизод
        ep = now - h * HOUR
        eng.db.add_message(OWNER, "out", "ты где?", ts=ep)
        eng.db.add_message(OWNER, "in", "тут", sender_id=OWNER, ts=ep + 0.5 * HOUR) if h == 6 else None
    log = [{"ts": now - 4 * HOUR, "ep": now - 5 * HOUR, "group": "чат", "hours": 4.5},
           {"ts": now - 3 * HOUR, "ep": now - 6 * HOUR, "group": "чат", "hours": 3.1}]
    eng.db.set("grudge:log", log)
    # второй эпизод кончился ответом через 0,5 ч — не обида; первый тянется до сих пор
    r = nightly.grudges(octx(eng), "Europe/Warsaw")
    txt = rel.read_text()
    assert "×1" in r and txt.count("обидно") == 1 and "points: 9" in txt
    assert eng.db.get("grudge:log") == []


async def test_grudge_points_zero_writes_nothing(tmp_path, monkeypatch):
    from core.life import nightly
    eng, rel = _grudge_env(tmp_path, monkeypatch, points=0)
    eng.db.set("grudge:log", [{"ts": time.time(), "group": "чат", "hours": 5.0}])
    before = rel.read_text()
    assert nightly.grudges(octx(eng), "Europe/Warsaw") is None
    assert rel.read_text() == before and eng.db.get("grudge:log") == []


# --- 3. близость --------------------------------------------------------------------------------------------

async def _closeness(tmp_path, monkeypatch, liked):
    from core.chat import scene
    eng, _ = make(tmp_path, extra=OPEN)
    eng.db.set("scene:log", [{"ts": time.time() - 100, "mode": "ролевая", "happened": "игра", "phase": "конец"}])

    async def ask(ctx, system, user, **kw):
        return json.dumps({"liked": liked, "try": [], "later": []}, ensure_ascii=False)
    monkeypatch.setattr("app.sdk.ask", ask)
    await scene.closeness_nightly(octx(eng))
    p = tmp_path / "persona" / "memory" / "близость.md"
    return eng, (p.read_text() if p.exists() else "")


async def test_liked_needs_evidence(tmp_path, monkeypatch):
    eng, txt = await _closeness(tmp_path, monkeypatch, [
        {"text": "повтор вкуса", "evidence": "repeated"}, {"text": "прямые слова", "evidence": "said"},
        {"text": "один раз зашло", "evidence": "once"}, {"text": "без поля"}, "строка без объекта"])
    assert "повтор вкуса" in txt and "прямые слова" in txt
    assert "один раз" not in txt and "без поля" not in txt and "без объекта" not in txt
    assert any(json.loads(r["data"])["what"] == "liked_no_evidence" for r in eng.db.events("suppressed"))


async def test_liked_prompt_asks_for_evidence(tmp_path, monkeypatch):
    from core.chat import scene
    assert '"evidence"' in scene.LIKED and "different days" in scene.LIKED


# --- 4. записная книжка -------------------------------------------------------------------------------------

def test_note_strips_model_date_uses_persona_tz_and_dedups(tmp_path):
    from app.persona import state_dir
    from core.life import state as S
    from core.people import notes
    eng, _ = make(tmp_path, extra=OPEN)
    c = octx(eng)
    assert notes.append_note(c, GUEST, "2026-12-01: любит кофе\n- 2026-12-02 — учится на третьем курсе") == "Saved."
    notes.append_note(c, GUEST, "любит кофе")                                  # то же, но без даты — дубль
    notes.append_note(c, GUEST, "Любит кофе\nновое")                           # тот же текст в другом регистре
    text = (state_dir(eng.cfg) / "memory" / "друзья.md").read_text()
    day = S.day(S.her_tz(c))
    assert text.count("любит кофе") == 1 and "2026-12-01" not in text and "2026-12-02" not in text
    assert f"- {day}: любит кофе" in text and f"- {day}: учится на третьем курсе" in text and f"- {day}: новое" in text


def test_note_too_long_line_is_cut_at_sentence_or_dropped(tmp_path):
    from app.persona import state_dir
    from core.people import notes
    eng, _ = make(tmp_path, extra=OPEN)
    c = octx(eng)
    two = ("Первая мысль о человеке. " * 10) + ("вторая без конца " * 20)
    notes.append_note(c, GUEST, two)
    notes.append_note(c, GUEST, "слово " * 100)                               # нет границы предложения — не пишем обрывок
    text = (state_dir(eng.cfg) / "memory" / "друзья.md").read_text()
    body = [l for l in text.splitlines() if l.startswith("- ")]
    assert len(body) == 1 and body[0].endswith("мысль о человеке.") and len(body[0]) < 450
    assert any(json.loads(r["data"])["what"] == "note_long" for r in eng.db.events("suppressed"))


# --- 5. план дня --------------------------------------------------------------------------------------------

async def test_dayplan_never_writes_life_log_and_reads_three_plans_from_state(tmp_path, monkeypatch):
    from app.persona import state_dir
    from core.life import dayplan as D
    from tests.test_skills import _plan_items
    eng, _ = make(tmp_path, [ChatResult(json.dumps({"items": _plan_items()}), [], "x")], extra=OPEN)
    log = state_dir(eng.cfg) / "memory" / "life-log.md"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text("- вымышленная строка в файле\n")
    eng.db.set(D.HISTORY, [{"date": f"2026-12-0{i}", "plan": f"09:00–10:00 дело {i}", "by": "утро"} for i in range(1, 6)])
    c = octx(eng)
    await D.make_plan(c)
    D.save(c, D.today(c)["items"], "правка")
    assert log.read_text() == "- вымышленная строка в файле\n"                 # файл не растёт и не читается
    body = eng.llm.reqs[0].messages[0]["content"]
    assert "вымышленная строка" not in body
    assert "дело 5" in body and "дело 4" in body and "дело 3" in body and "дело 2" not in body
    assert len(eng.db.get(D.HISTORY)) <= D.HISTORY_KEEP and eng.db.get(D.HISTORY)[-1]["by"] == "правка"


def test_nudge_does_not_tell_to_write_life_log():
    import inspect
    from core.life import nudge
    assert "life-log" not in inspect.getsource(nudge)


async def test_nightly_memory_holds_the_lock_only_for_the_write_and_drops_a_forgotten_result(tmp_path):
    import asyncio
    from app.persona import state_dir
    from core.core import forget
    from core.life import memlock, nightly
    eng, _ = make(tmp_path, [ChatResult('{"memory": null, "summary": "- итог дня"}', [], "x:y")], extra={**OPEN, "paths": {"state": str(tmp_path / "st")}})
    ts = time.time() - HOUR
    eng.db.add_message(OWNER, "in", "привет", sender_id=OWNER, ts=ts)
    assert memlock.lock() is memlock.lock()
    async with memlock.lock():                                  # замок занят: модель всё равно отработала, ждём только запись
        task = asyncio.ensure_future(nightly.nightly_memory(octx(eng)))
        await asyncio.sleep(0.1)
        assert not task.done() and len(eng.llm.reqs) == 1
        assert not list((state_dir(eng.cfg) / "memory").glob("*.md"))
    await asyncio.wait_for(task, 5)
    assert "итог дня" in "".join(p.read_text() for p in (state_dir(eng.cfg) / "memory").glob("*.md"))
    # стёрли период, пока модель думала, — результат выброшен
    eng.llm.script.append(ChatResult('{"memory": null, "summary": "- про стёртое"}', [], "x:y"))
    orig = eng.llm.chat

    async def erase_meanwhile(req, **kw):
        forget.forget(octx(eng), ts - 10, ts + 10)
        return await orig(req, **kw)
    eng.llm.chat = erase_meanwhile
    await nightly.nightly_memory(octx(eng))
    assert "про стёртое" not in "".join(p.read_text() for p in (state_dir(eng.cfg) / "memory").glob("*.md"))


async def test_ideas_turn_waits_for_the_lock_only_up_to_the_limit_then_defers_to_night(tmp_path, monkeypatch):
    import asyncio
    from app.engine import Ctx
    from core.life import memlock
    from tests.test_ideas import _ideas
    from tests.test_skills import OWNER as O
    eng, I = _ideas(tmp_path)
    me = Ctx(eng, O, "owner", O, [])
    assert I.S.memory_lock is memlock.lock
    # замок освободили вовремя — запись прошла после ожидания
    async with memlock.lock():
        task = asyncio.ensure_future(I.self_view(me, "like", "мне нравится, что я не сдаюсь в споре"))
        await asyncio.sleep(0.05)
        assert not task.done()
    assert await asyncio.wait_for(task, 5) == "Saved." and "не сдаюсь" in I.read(me)
    # замок занят дольше предела (ночная задача с моделью) — ход не ждёт: запись в state, ночью в файл
    monkeypatch.setattr(I, "LOCK_WAIT_SEC", 0.1)
    async with memlock.lock():
        t0 = time.monotonic()
        assert await I.self_view(me, "deny", "характер без спроса не трогай") == "Saved."
        assert time.monotonic() - t0 < 2
        assert "характер без спроса" not in I.read(me) and I._st(me)["deferred"] == [{"kind": "deny", "text": "характер без спроса не трогай"}]
    await I._flush_deferred(me)
    assert "характер без спроса" in I.read(me) and "deferred" not in I._st(me)


def test_memlock_epoch_grows_when_a_period_is_forgotten(tmp_path):
    from core.core import forget
    from core.life import memlock
    eng, _ = make(tmp_path, extra=OPEN)
    e0 = memlock.epoch()
    forget.forget(octx(eng), time.time() - 2 * 86400, time.time() - 2 * 86400 + 600)
    assert memlock.epoch() == e0 + 1


async def test_journal_does_not_hold_the_lock_during_the_model_call_and_drops_a_forgotten_result(tmp_path):
    import asyncio
    from core.core import forget
    from core.life import journal, memlock
    eng, _ = make(tmp_path, [_entries(OWNER, "Друг рассказал новость")], extra=OPEN)
    ts = time.time() - 600
    eng.db.add_message(OWNER, "in", "привет", sender_id=OWNER, ts=ts)
    entered, release = asyncio.Event(), asyncio.Event()
    orig = eng.llm.chat

    async def slow(req, **kw):
        entered.set()
        await release.wait()
        return await orig(req, **kw)
    eng.llm.chat = slow
    task = asyncio.ensure_future(journal.journal_tick(octx(eng)))
    await asyncio.wait_for(entered.wait(), 5)
    async with asyncio.timeout(1):                              # модель думает, а замок свободен
        async with memlock.lock():
            forget.forget(octx(eng), ts - 10, ts + 10)           # стёрли период, пока модель думала
    release.set()
    await asyncio.wait_for(task, 5)
    assert journal.entries(octx(eng)) == []                      # результат про стёртое выброшен
    assert any(json.loads(r["data"])["what"] == "journal_forgotten" for r in eng.db.events("suppressed"))
