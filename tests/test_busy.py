"""Занятость (core/life/busy.py): минутка отвечает обычным ходом на пачку из messages (как сон), гейт ведёт `held`;
групповой ход отпускает придержанную личку (вариант Б)."""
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


def _held_row(eng, text, mid, ts):
    """Придержанное сообщение лежит только в таблице messages (гейт остановил ход до записи в историю)."""
    eng.db.add_message(OWNER, "in", text, tg_id=mid, sender_id=OWNER, ts=ts)
    return {"id": mid, "ts": ts}


def _prompt(eng):
    return str(eng.llm.reqs[0].messages)


# --- ответ после занятости: обычный ход на пачку из messages (как у сна) -------------------
async def test_the_minute_replies_with_a_batch_from_messages_the_model_sees_the_text(tmp_path, monkeypatch):
    _free_to_write(monkeypatch)
    eng, ch = make(tmp_path, [ChatResult("[[reply_to:21]] ага, смотрю", [], "x:y")])
    t1, t2 = time.time() - 600, time.time() - 300
    _pending(eng, [_held_row(eng, "скучаю по тебе", 21, t1), _held_row(eng, "ты где пропала", 22, t2)])
    await busy.busy_pending(octx(eng))
    assert "скучаю по тебе" in _prompt(eng) and "ты где пропала" in _prompt(eng)     # текст, а не только номера
    assert ch.sent == [(OWNER, "ага, смотрю")]
    assert [r["reply_to"] for r in _out(eng)] == [21]                                  # цитата по номеру настоящая
    b = eng.db.get("busy")
    assert not b.get("pending") and not b.get("held")


async def test_gate_lets_the_answering_turn_through_and_the_mark_is_removed(tmp_path, monkeypatch):
    _free_to_write(monkeypatch)
    eng, _ = make(tmp_path, [ChatResult("тут", [], "x:y")])
    eng.db.set("busy", {"until": time.time() + 3600, "why": "пары", "pending": True, "nextReplyAt": 0,
                        "held": [_held_row(eng, "привет", 21, time.time() - 60)]})
    seen = []
    real = eng.llm.chat

    async def chat(req, role="chat", prefer=None):
        batch = [msg(OWNER, "ещё", mid=30)]
        seen.append((eng.db.get("busy:answering"), busy.busy_gate(octx(eng, batch), batch)))   # занятость идёт, а гейт молчит
        return await real(req, role=role, prefer=prefer)
    eng.llm.chat = chat
    await busy.busy_pending(octx(eng))
    assert seen and seen[0][0] and seen[0][1] is None
    assert not eng.db.get("busy:answering")
    assert not eng.db.get("busy").get("held")                                         # гейт ничего не дописал


async def test_answering_mark_is_removed_when_the_turn_fails(tmp_path, monkeypatch):
    _free_to_write(monkeypatch)
    eng, _ = make(tmp_path, [])
    _pending(eng, [_held_row(eng, "привет", 21, time.time() - 60)])

    async def boom(batch):
        assert eng.db.get("busy:answering")                          # метка стоит, пока идёт ход
        raise RuntimeError("ход упал")
    monkeypatch.setattr(eng, "reply", boom)                           # сам ход ловит ошибки модели — роняем его целиком
    with pytest.raises(RuntimeError):
        await busy.busy_pending(octx(eng))
    assert not eng.db.get("busy:answering")


async def test_stale_answering_mark_does_not_open_the_gate_forever(tmp_path):
    """Процесс убит посреди ответа — метка осталась в базе; занятость снова придерживает."""
    eng, _ = make(tmp_path)
    eng.db.set("busy", {"until": time.time() + 3600, "why": "пары"})
    eng.db.set("busy:answering", time.time() - 3 * 3600)
    batch = [msg(OWNER, "скучаю", mid=11)]
    assert isinstance(busy.busy_gate(octx(eng, batch), batch), Gate)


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
    row = _held_row(eng, "скучаю", 11, time.time() - 60)
    batch = [msg(OWNER, "скучаю", mid=11, ts=row["ts"])]
    busy.busy_gate(octx(eng, batch), batch)
    eng.db = DB(tmp_path / "e.db")                                    # перезапуск: тот же файл базы, память пуста
    eng.db.set("busy", {**eng.db.get("busy"), "until": 0, "nextReplyAt": 0})
    await busy.busy_pending(octx(eng))
    assert "скучаю" in _prompt(eng) and ch.sent == [(OWNER, "тут")]


# --- приёмка ведущего: на придержанное отвечают один раз, и ничего не теряется ------------
async def test_message_after_busy_ended_is_held_too_and_answered_once_with_the_rest(tmp_path, monkeypatch):
    """Занятость кончилась, минутка не сработала, владелец пишет снова: придержано, минутка — один ход на всё."""
    _free_to_write(monkeypatch)
    eng, ch = make(tmp_path, [ChatResult("о, я освободилась", [], "x:y"), ChatResult("второй раз", [], "x:y")])
    eng.db.set("busy", {"until": time.time() + 3600, "why": "пары"})
    first = _held_row(eng, "скучаю", 11, time.time() - 120)
    batch = [msg(OWNER, "скучаю", mid=11, ts=first["ts"])]
    assert isinstance(busy.busy_gate(octx(eng, batch), batch), Gate)
    eng.db.set("busy", {**eng.db.get("busy"), "until": time.time() - 1})        # занятость истекла
    second = _held_row(eng, "ты тут?", 12, time.time() - 30)
    batch = [msg(OWNER, "ты тут?", mid=12, ts=second["ts"])]
    assert isinstance(busy.busy_gate(octx(eng, batch), batch), Gate)            # не идёт обычным ходом: придержано
    b = eng.db.get("busy")
    assert [h["id"] for h in b["held"]] == [11, 12] and b["nextReplyAt"] <= time.time()
    await busy.busy_pending(octx(eng))
    await busy.busy_pending(octx(eng))                                           # вторая минутка молчит
    assert ch.sent == [(OWNER, "о, я освободилась")]                             # один ответ одного хода на всё
    assert "скучаю" in _prompt(eng) and "ты тут?" in _prompt(eng) and len(eng.llm.reqs) == 1
    assert not eng.db.get("busy").get("pending") and not eng.db.get("busy").get("held")


async def test_held_message_without_number_is_in_the_batch_by_time_and_answered(tmp_path, monkeypatch):
    """Сообщение без номера (msg_id None) учитывается по времени, попадает в пачку и получает ответ."""
    _free_to_write(monkeypatch)
    eng, ch = make(tmp_path, [ChatResult("тут я", [], "x:y")])
    eng.db.set("busy", {"until": time.time() + 3600, "why": "пары"})
    row = _held_row(eng, "скучаю без номера", None, time.time() - 60)
    batch = [msg(OWNER, "скучаю без номера", mid=None, ts=row["ts"])]
    assert isinstance(busy.busy_gate(octx(eng, batch), batch), Gate)
    assert eng.db.get("busy")["held"] == [{"id": None, "ts": row["ts"]}]
    eng.db.set("busy", {**eng.db.get("busy"), "until": 0, "nextReplyAt": 0})
    await busy.busy_pending(octx(eng))
    assert "скучаю без номера" in _prompt(eng)
    assert ch.sent == [(OWNER, "тут я")]


# --- часть 1, вариант Б: групповой ход отпускает личку ------------------------------------
async def test_group_turn_releases_the_held_private_chat(tmp_path, monkeypatch):
    _free_to_write(monkeypatch)
    eng, _ = make(tmp_path, [ChatResult("я тут", [], "x:y"), ChatResult("давай, что там", [], "x:y")])
    eng.db.set("busy", {"until": time.time() + 3600, "why": "пары", "pending": True, "nextReplyAt": time.time() + 1500,
                        "held": [_held_row(eng, "ты где", 11, time.time() - 100)]})
    await eng.reply([msg(GROUP, "аня, ты где", sender=OWNER, mentioned=True)])
    assert eng.db.get("busy")["nextReplyAt"] <= time.time()
    await busy.busy_pending(octx(eng))                               # минутная задача отвечает в личке
    assert [c for c, _ in eng.channel.sent] == [GROUP, OWNER]


async def test_variant_b_group_turn_does_nothing_without_a_held_chat(tmp_path):
    eng, _ = make(tmp_path, [ChatResult("я тут", [], "x:y")])
    eng.db.set("busy", {"until": time.time() + 3600, "why": "пары", "pending": False, "nextReplyAt": 0})
    await eng.reply([msg(GROUP, "аня, ты где", sender=OWNER, mentioned=True)])
    assert eng.db.get("busy") == {"until": eng.db.get("busy")["until"], "why": "пары", "pending": False, "nextReplyAt": 0}


async def test_message_breaking_through_with_held_joins_them_nothing_lost(tmp_path, monkeypatch):
    """Важное прошло сквозь занятость, а придержанное ещё есть: оно не очищается вслепую —
    новое идёт к придержанному, минутка сразу отвечает одним ходом на всё (тексты обоих в запросе)."""
    _free_to_write(monkeypatch)
    eng, ch = make(tmp_path, [ChatResult("всё прочла", [], "x:y")])
    eng.db.set("busy", {"until": time.time() + 3600, "why": "пары"})
    eng.db.add_message(OWNER, "in", "скучаю", tg_id=11, sender_id=OWNER, ts=time.time() - 100)
    first = [msg(OWNER, "скучаю", mid=11, ts=time.time() - 100)]
    assert isinstance(busy.busy_gate(octx(eng, first), first), Gate)
    eng.db.add_message(OWNER, "in", "", tg_id=12, sender_id=OWNER, ts=time.time())
    shot = [msg(OWNER, "", mid=12, media=[Media("photo")])]
    assert isinstance(busy.busy_gate(octx(eng, shot), shot), Gate)
    b = eng.db.get("busy")
    assert [h["id"] for h in b["held"]] == [11, 12] and b["nextReplyAt"] <= time.time()
    await busy.busy_pending(octx(eng))
    assert ch.sent == [(OWNER, "всё прочла")]
    assert "скучаю" in str(eng.llm.reqs[-1].messages)


async def test_minute_waits_while_asleep(tmp_path, monkeypatch):
    _free_to_write(monkeypatch)
    eng, ch = make(tmp_path, [ChatResult("лишнее", [], "x:y")])
    _pending(eng, [_held_row(eng, "ты где", 21, time.time() - 60)])
    monkeypatch.setattr(S, "asleep", lambda db: True)
    await busy.busy_pending(octx(eng))
    assert ch.sent == [] and eng.db.get("busy")["held"]


async def test_old_unheld_question_is_not_in_the_answer_batch(tmp_path, monkeypatch):
    """Причина хотфикса («отвечает в четвёртый раз»): давнее непридержанное сообщение в пачку не попадает."""
    _free_to_write(monkeypatch)
    eng, _ = make(tmp_path, [ChatResult("ага", [], "x:y")])
    eng.db.add_message(OWNER, "in", "давний вопрос", tg_id=5, sender_id=OWNER, ts=time.time() - 7200)
    _pending(eng, [_held_row(eng, "ты где", 21, time.time() - 60)])
    seen = []
    real = eng.reply

    async def spy(batch):
        seen.extend(m.text for m in batch)
        return await real(batch)
    monkeypatch.setattr(eng, "reply", spy)
    await busy.busy_pending(octx(eng))
    assert seen == ["ты где"]


async def test_break_through_with_empty_held_clears_pending(tmp_path):
    eng, _ = make(tmp_path)
    eng.db.set("busy", {"until": time.time() + 3600, "why": "пары", "pending": True, "nextReplyAt": time.time() + 600, "held": []})
    batch = [msg(OWNER, "", mid=12, media=[Media("photo")])]
    assert busy.busy_gate(octx(eng, batch), batch) is None
    assert not eng.db.get("busy")["pending"]


async def test_old_list_mark_from_previous_build_does_not_break_the_gate(tmp_path):
    eng, _ = make(tmp_path)
    eng.db.set("busy:answering", [21])
    assert busy._answering(octx(eng)) is False


# --- busy_set не теряет придержанное (условие приёмки ведущего) ---------------------------
async def test_busy_set_again_keeps_held_and_pending(tmp_path):
    eng, _ = make(tmp_path)
    t = time.time() + 900
    _pending(eng, [{"id": 21, "ts": time.time() - 60}], until=time.time() + 600, nextReplyAt=t)
    await busy.busy_set(octx(eng), 60, "пары")
    b = eng.db.get("busy")
    assert b["pending"] and [h["id"] for h in b["held"]] == [21] and b["nextReplyAt"] == t and b["until"] > time.time() + 3000


async def test_busy_set_zero_with_held_answers_them_at_once(tmp_path, monkeypatch):
    _free_to_write(monkeypatch)
    eng, ch = make(tmp_path, [ChatResult("всё, свободна", [], "x:y")])
    _pending(eng, [_held_row(eng, "ты где", 21, time.time() - 60)], until=time.time() + 600, nextReplyAt=time.time() + 900)
    await busy.busy_set(octx(eng), 0)
    assert not S.busy(eng.db) and eng.db.get("busy")["nextReplyAt"] <= time.time() and eng.db.get("busy")["why"] == "пары"
    await busy.busy_pending(octx(eng))
    assert ch.sent == [(OWNER, "всё, свободна")]


async def test_busy_set_zero_without_held_clears_everything(tmp_path):
    eng, _ = make(tmp_path)
    eng.db.set("busy", {"until": time.time() + 600, "why": "пары", "pending": False, "nextReplyAt": 0})
    await busy.busy_set(octx(eng), 0)
    assert eng.db.get("busy") == {}


async def test_busy_over_while_asleep_keeps_held_for_after_waking(tmp_path, monkeypatch):
    """Закрепление нынешнего поведения: занятость кончилась во сне — минутка ждёт, придержанное цело;
    утром отвечают и wake_inbox (ночные), и минутка (придержанное до сна) — два хода подряд возможны."""
    _free_to_write(monkeypatch)
    eng, ch = make(tmp_path, [ChatResult("доброе", [], "x:y")])
    _pending(eng, [_held_row(eng, "ты где", 21, time.time() - 600)])
    monkeypatch.setattr(S, "asleep", lambda db: True)
    await busy.busy_pending(octx(eng))
    assert ch.sent == [] and [h["id"] for h in eng.db.get("busy")["held"]] == [21]
    monkeypatch.setattr(S, "asleep", lambda db: False)
    await busy.busy_pending(octx(eng))
    assert ch.sent == [(OWNER, "доброе")]


async def test_busy_set_does_not_revive_held_after_manual_free(tmp_path):
    """«Освободить» снял pending, held остался: новый busy_set не воскрешает давние номера."""
    eng, _ = make(tmp_path)
    eng.db.set("busy", {"until": 0, "why": "пары", "pending": False, "nextReplyAt": 0, "held": [{"id": 21, "ts": time.time() - 3600}]})
    await busy.busy_set(octx(eng), 30, "пары")
    b = eng.db.get("busy")
    assert not b.get("held") and not b["pending"]


async def test_minute_turn_while_busy_tells_her_she_has_a_minute(tmp_path):
    """v2: на время хода «после занятости» мысль знает, что у неё минутка и надо ответить на накопившееся."""
    eng, _ = make(tmp_path)
    eng.db.set("busy", {"until": time.time() + 3600, "why": "пары"})
    assert "minute" not in busy.busy_signal(octx(eng))
    eng.db.set("busy:answering", time.time())
    assert "minute" in busy.busy_signal(octx(eng))


async def test_minute_turn_cannot_quote_an_old_message_outside_the_batch(tmp_path, monkeypatch):
    """Ход по пачке цитирует только придержанное: метка на давний номер срезается, текст уходит без цитаты."""
    _free_to_write(monkeypatch)
    eng, _ = make(tmp_path, [ChatResult("[[reply_to:8001]] сдала давно, не напоминай", [], "x:y")])
    eng.db.add_message(OWNER, "in", "ты коллоквиум сдала?", tg_id=8001, sender_id=OWNER, ts=time.time() - 7200)
    _pending(eng, [_held_row(eng, "скинешь конспект?", 21, time.time() - 60)])
    await busy.busy_pending(octx(eng))
    out = _out(eng)
    assert out and "сдала давно" in out[-1]["text"] and out[-1]["reply_to"] != 8001


async def test_minute_turn_keeps_a_quote_of_a_held_message(tmp_path, monkeypatch):
    _free_to_write(monkeypatch)
    eng, _ = make(tmp_path, [ChatResult("[[reply_to:21]] скину вечером", [], "x:y")])
    _pending(eng, [_held_row(eng, "скинешь конспект?", 21, time.time() - 60)])
    await busy.busy_pending(octx(eng))
    out = _out(eng)
    assert out and out[-1]["reply_to"] == 21


async def test_ordinary_turn_may_quote_any_message(tmp_path):
    eng, _ = make(tmp_path)
    assert busy.busy_cut_quote(octx(eng), "[[reply_to:8001]] да") == "[[reply_to:8001]] да"


async def test_extending_busy_with_the_minute_already_due_answers_at_once(tmp_path, monkeypatch):
    """Продление при nextReplyAt в прошлом: время ответа сохраняется — минутка отвечает сразу, хотя занятость снова идёт."""
    _free_to_write(monkeypatch)
    eng, _ = make(tmp_path, [ChatResult("тут я", [], "x:y")])
    _pending(eng, [_held_row(eng, "привет", 21, time.time() - 60)], nextReplyAt=time.time() - 30)
    await busy.busy_set(octx(eng), 60, "пары")
    assert S.busy(eng.db) and eng.db.get("busy")["nextReplyAt"] < time.time()
    await busy.busy_pending(octx(eng))
    assert _out(eng)
