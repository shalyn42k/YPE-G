"""Занятость (core/life/busy.py), хотфикс Р96: ответ после занятости — только на придержанное (часть 2);
групповой ход отпускает придержанную личку (часть 1, вариант Б)."""
from __future__ import annotations

import time

import pytest

from app.channels.base import Media
from app.db import DB
from app.engine import Ctx, Gate
from app.llm.base import ChatResult
from core.life import busy
from core.life import state as S
from tests.test_skills import GROUP, OWNER, make, msg


def octx(eng, batch=()):
    return Ctx(eng, OWNER, "owner", OWNER, list(batch))


def _free_to_write(monkeypatch):
    """Общий вход «можно писать первой» не предмет этих тестов: пускаем."""
    monkeypatch.setattr(S, "can_initiate", lambda *a, **k: (True, ""))


def _pending(eng, held, **kw):
    eng.db.set("busy", {"until": 0, "why": "пары", "pending": True, "nextReplyAt": 0, **({"held": held} if held is not None else {}), **kw})


def _out(eng):
    return [r for r in eng.db.recent_messages(OWNER, 20) if r["direction"] == "out"]


# --- учёт придержанного ----------------------------------------------------------------
async def test_gate_records_numbers_and_times_of_held_messages(tmp_path):
    eng, _ = make(tmp_path)
    eng.db.set("busy", {"until": time.time() + 3600, "why": "пары"})
    for batch in ([msg(OWNER, "скучаю", mid=11, ts=1000.0)], [msg(OWNER, "ты где", mid=12, ts=1060.0)]):
        assert isinstance(busy.busy_gate(octx(eng, batch), batch), Gate)
    b = eng.db.get("busy")
    assert b["pending"] and [h["id"] for h in b["held"]] == [11, 12] and [h["ts"] for h in b["held"]] == [1000.0, 1060.0]


async def test_gate_does_not_record_the_same_message_twice(tmp_path):
    eng, _ = make(tmp_path)
    eng.db.set("busy", {"until": time.time() + 3600, "why": "пары"})
    batch = [msg(OWNER, "скучаю", mid=11)]
    busy.busy_gate(octx(eng, batch), batch)
    busy.busy_gate(octx(eng, batch), batch)
    assert [h["id"] for h in eng.db.get("busy")["held"]] == [11]


# --- ответ после занятости: только на придержанное ---------------------------------------
async def test_answer_after_busy_names_only_the_held_messages(tmp_path, monkeypatch):
    _free_to_write(monkeypatch)
    eng, _ = make(tmp_path, [ChatResult("ага, смотрю", [], "x:y")])
    eng.db.add_message(OWNER, "in", "давний вопрос", tg_id=5, sender_id=OWNER, ts=time.time() - 7200)
    t1, t2 = time.time() - 600, time.time() - 300
    _pending(eng, [{"id": 21, "ts": t1}, {"id": 22, "ts": t2}])
    await busy.busy_pending(octx(eng))
    prompt = eng.llm.reqs[0].messages[-1]["content"]
    assert "21" in prompt and "22" in prompt and S.hm(S.his_tz(octx(eng)), t1) in prompt and S.hm(S.his_tz(octx(eng)), t2) in prompt
    assert "above" not in prompt                                       # «последние выше» убрано
    assert "давний" not in prompt
    b = eng.db.get("busy")
    assert not b.get("pending") and not b.get("held")                  # после ответа пусто


async def test_quote_outside_the_held_is_cut_and_the_text_stays(tmp_path, monkeypatch):
    _free_to_write(monkeypatch)
    eng, ch = make(tmp_path, [ChatResult("[[reply_to:5]] про давнее\n\n[[reply_to:21]] про это", [], "x:y")])
    _pending(eng, [{"id": 21, "ts": time.time() - 60}])
    seen = []
    real = eng.llm.chat

    async def chat(req, role="chat", prefer=None):
        seen.append(eng.db.get("busy:answering"))
        return await real(req, role=role, prefer=prefer)
    eng.llm.chat = chat
    await busy.busy_pending(octx(eng))
    assert seen and seen[0]                                           # метка стоит, пока идёт служебный ход
    assert not eng.db.get("busy:answering")                           # и снята после
    assert ch.sent == [(OWNER, "про давнее"), (OWNER, "про это")]
    assert [r["reply_to"] for r in _out(eng)] == [None, 21]


async def test_answering_mark_is_removed_when_the_turn_fails(tmp_path, monkeypatch):
    _free_to_write(monkeypatch)
    eng, _ = make(tmp_path, [])                                      # пустой сценарий: модель падает
    _pending(eng, [{"id": 21, "ts": time.time() - 60}])
    with pytest.raises(Exception):
        await busy.busy_pending(octx(eng))
    assert not eng.db.get("busy:answering")


async def test_quote_in_an_ordinary_turn_is_not_cut(tmp_path):
    eng, _ = make(tmp_path, [ChatResult("[[reply_to:5]] ответ", [], "x:y")])
    eng.db.set("busy", {"until": 0, "held": [{"id": 21, "ts": time.time()}]})
    await eng.reply([msg(OWNER, "привет", mid=30)])
    assert [r["reply_to"] for r in _out(eng)] == [5]                  # метки busy:answering нет — хук не срабатывает


async def test_empty_held_means_no_turn_and_pending_is_cleared(tmp_path, monkeypatch):
    _free_to_write(monkeypatch)
    for i, held in enumerate(([], None)):                            # пустой и состояние старого образца без поля
        eng, ch = make(tmp_path / str(i), [ChatResult("лишнее", [], "x:y")])
        _pending(eng, held)
        await busy.busy_pending(octx(eng))
        assert eng.llm.reqs == [] and ch.sent == [] and not eng.db.get("busy")["pending"]


async def test_held_survives_a_restart(tmp_path, monkeypatch):
    _free_to_write(monkeypatch)
    eng, ch = make(tmp_path, [ChatResult("тут", [], "x:y")])
    eng.db.set("busy", {"until": time.time() + 3600, "why": "пары"})
    batch = [msg(OWNER, "скучаю", mid=11)]
    busy.busy_gate(octx(eng, batch), batch)
    eng.db = DB(tmp_path / "e.db")                                    # перезапуск: тот же файл базы, память пуста
    eng.db.set("busy", {**eng.db.get("busy"), "until": 0, "nextReplyAt": 0})
    await busy.busy_pending(octx(eng))
    assert "11" in eng.llm.reqs[0].messages[-1]["content"] and ch.sent == [(OWNER, "тут")]


async def test_message_that_broke_through_clears_held(tmp_path):
    eng, _ = make(tmp_path)
    eng.db.set("busy", {"until": time.time() + 3600, "why": "пары", "pending": True, "nextReplyAt": time.time() + 600,
                        "held": [{"id": 11, "ts": time.time() - 100}]})
    shot = Media("photo")
    batch = [msg(OWNER, "", mid=12, media=[shot])]
    assert busy.busy_gate(octx(eng, batch), batch) is None
    b = eng.db.get("busy")
    assert not b["pending"] and not b.get("held")


# --- часть 1, вариант Б: групповой ход отпускает личку ------------------------------------
async def test_group_turn_releases_the_held_private_chat(tmp_path, monkeypatch):
    _free_to_write(monkeypatch)
    eng, _ = make(tmp_path, [ChatResult("я тут", [], "x:y"), ChatResult("давай, что там", [], "x:y")])
    eng.db.set("busy", {"until": time.time() + 3600, "why": "пары", "pending": True, "nextReplyAt": time.time() + 1500,
                        "held": [{"id": 11, "ts": time.time() - 100}]})
    await eng.reply([msg(GROUP, "аня, ты где", sender=OWNER, mentioned=True)])
    assert eng.db.get("busy")["nextReplyAt"] <= time.time()
    await busy.busy_pending(octx(eng))                               # минутная задача отвечает в личке
    assert [c for c, _ in eng.channel.sent] == [GROUP, OWNER]


async def test_variant_b_group_turn_does_nothing_without_a_held_chat(tmp_path):
    eng, _ = make(tmp_path, [ChatResult("я тут", [], "x:y")])
    eng.db.set("busy", {"until": time.time() + 3600, "why": "пары", "pending": False, "nextReplyAt": 0})
    await eng.reply([msg(GROUP, "аня, ты где", sender=OWNER, mentioned=True)])
    assert eng.db.get("busy") == {"until": eng.db.get("busy")["until"], "why": "пары", "pending": False, "nextReplyAt": 0}


async def test_stale_answering_mark_does_not_cut_an_ordinary_turn(tmp_path):
    """Процесс убит посреди ответа после занятости — метка осталась в базе; обычный ход владельца цитату не теряет."""
    eng, _ = make(tmp_path, [ChatResult("[[reply_to:5]] ответ", [], "x:y")])
    eng.db.set("busy:answering", [21])
    await eng.reply([msg(OWNER, "привет", mid=30)])
    assert [r["reply_to"] for r in _out(eng)] == [5]
