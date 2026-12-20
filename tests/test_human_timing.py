"""Скорость как у человека: «печатает…» столько, сколько печатают эти символы; статусы — в журнал для «мозга»."""
import asyncio
import json
import time

import pytest

from app.llm.base import ChatResult
from app.text import typing_seconds
from core.chat.voice import hold_seconds, ogg_seconds
from core.debug.thoughts import timeline_lines
from tests.test_engine import OWNER, make, msg


@pytest.fixture
def slept(monkeypatch):
    """asyncio.sleep без ожидания: копим, сколько «проспали»."""
    log: list[float] = []
    real = asyncio.sleep

    async def fake(sec, *a, **k):
        log.append(sec)
        await real(0)
    monkeypatch.setattr(asyncio, "sleep", fake)
    return log


def human(tmp_path, script):
    eng, ch = make(tmp_path, script)
    eng.human_delay = True
    eng.typing_cps = [5.0, 5.0]
    return eng, ch


def statuses(eng, kind=None):
    rows = eng.db.conn.execute("SELECT data FROM events WHERE kind='status' ORDER BY id").fetchall()
    out = [json.loads(r[0]) for r in rows]
    return [s for s in out if s["k"] == kind] if kind else out


def test_typing_seconds():
    assert typing_seconds("а" * 50, 5) == 10
    assert typing_seconds("ок", 5) == 1.0            # короткое — всё равно секунда
    assert typing_seconds("а" * 5000, 5, cap=60) == 60


async def test_reply_types_full_time_even_after_slow_model(tmp_path, slept):
    text = "слушай а ты вчера дошёл до дома нормально"       # 42 символа → 8.4 с при 5 симв/с
    eng, ch = human(tmp_path, [ChatResult(text, [], "x:y")])
    m = msg(OWNER, "ну что")
    m.ts = time.time() - 300                                # модель «думала» долго — печатать всё равно надо
    eng.last_inbound[OWNER] = m
    await eng.reply([m])
    assert [t for _, t in ch.sent] == [text]
    typing = statuses(eng, "typing")
    assert len(typing) == 1 and typing[0]["sec"] == pytest.approx(len(text) / 5, abs=0.01)
    assert statuses(eng, "sent")[0]["n"] == len(text)


async def test_service_turn_also_types(tmp_path, slept):
    eng, ch = human(tmp_path, [ChatResult("доброе утро", [], "x:y")])
    await eng.service_turn(OWNER, "напиши первой")
    assert ch.sent and statuses(eng, "typing")[0]["sec"] == pytest.approx(len("доброе утро") / 5, abs=0.01)


async def test_typing_stops_when_he_writes(tmp_path, monkeypatch):
    eng, ch = human(tmp_path, [ChatResult("очень длинный ответ " * 10, [], "x:y")])
    m = msg(OWNER, "эй")
    eng.last_inbound[OWNER] = m
    real = asyncio.sleep
    n = {"i": 0}

    async def fake(sec, *a, **k):
        n["i"] += 1
        if n["i"] == 2:                                     # посреди «печатает» пришло ещё сообщение
            eng.last_inbound[OWNER] = msg(OWNER, "алло", mid=2)
            eng.last_inbound[OWNER].ts = time.time() + 1
        await real(0)
    monkeypatch.setattr(asyncio, "sleep", fake)
    assert await eng.reply([m]) == [] and ch.sent == []
    assert eng.db.get(f"unsaid:{OWNER}")["parts"]           # недосказанное отложено
    assert statuses(eng, "typing")[0]["sec"] < 10
    said = [h["content"] for h in eng.db.history(OWNER) if h["role"] == "assistant"]
    assert not any("очень длинный" in (c or "") for c in said)   # не ушло — в истории не «сказано»


async def test_new_message_does_not_kill_reply_in_progress(tmp_path, monkeypatch):
    """Пока персона «печатает», в чат пришло ещё сообщение: ход не отменяется молча — недосказанное в unsaid,
    в истории его нет как сказанного, а на новое сообщение — следующим ходом."""
    eng, ch = human(tmp_path, [ChatResult("410 в месяц за болванку которая код пишет", [], "x:y"),
                               ChatResult("ну берите без меня", [], "x:y")])
    eng.debounce = 0
    eng.quiet_after_typing = (0, 0)
    real = asyncio.sleep
    n = {"i": 0, "fired": False}

    async def fake(sec, *a, **k):
        n["i"] += 1
        if eng.db.conn.execute("SELECT 1 FROM events WHERE kind='turn'").fetchone() and not n["fired"]:
            n["fired"] = True                               # первый ответ уже «печатается» — тут приходит новое
            m2 = msg(OWNER, "ну так что, берём или нет", mid=2)   # содержательное — мелкая дописка ответ бы не отменила
            m2.ts = time.time()
            await eng.on_message(m2)
        await real(0)
    monkeypatch.setattr(asyncio, "sleep", fake)
    await eng.on_message(msg(OWNER, "берём подписку?", mid=1))
    for _ in range(200):
        if len(eng.llm.reqs) >= 2 and not eng.busy(OWNER):
            break
        await real(0.01)
    assert [t for _, t in ch.sent] == ["ну берите без меня"]
    said = " ".join(h["content"] or "" for h in eng.db.history(OWNER) if h["role"] == "assistant")
    assert "болванку" not in said and "без меня" in said
    assert "болванку" in eng.db.get(f"unsaid:{OWNER}")["parts"][0]   # недосказанное — для подсказки «недоговорено»


async def test_messages_during_reply_get_one_answer(tmp_path):
    """Пока персона отвечает, пришло ещё три пачки — после ответа один ход на всё, а не три в очереди."""
    eng, ch = make(tmp_path, [ChatResult("раз", [], "x:y"), ChatResult("на всё сразу", [], "x:y"),
                              ChatResult("лишний", [], "x:y")])
    eng.debounce = 0
    eng.quiet_after_typing = (0, 0)
    lock = eng.lock(OWNER)
    await lock.acquire()                     # «персона сейчас пишет ответ»
    for i in range(3):
        await eng.on_message(msg(OWNER, f"ещё {i}", mid=10 + i))
        await asyncio.sleep(0.05)            # отдельные пачки: каждая успевает дождаться тишины
    assert not eng.llm.reqs
    lock.release()
    for _ in range(100):
        if eng.llm.reqs and not eng.busy(OWNER):
            break
        await asyncio.sleep(0.05)
    await asyncio.sleep(0.4)
    assert len(eng.llm.reqs) == 1
    last = eng.llm.reqs[0].messages[-1]["content"]
    assert all(f"ещё {i}" in str(last) for i in range(3))


async def test_read_goes_to_journal(tmp_path):
    eng, ch = make(tmp_path, [ChatResult("ок", [], "x:y")])
    await eng.reply([msg(OWNER, "привет", mid=7)])
    assert statuses(eng, "read") == [{"k": "read", "chat": OWNER, "msg": 7}]


def test_ogg_seconds():
    def page(granule: int) -> bytes:
        return b"OggS" + b"\0\0" + granule.to_bytes(8, "little") + b"\0" * 20
    assert ogg_seconds(page(0) + b"x" * 100 + page(48000 * 3)) == pytest.approx(3.0)
    assert ogg_seconds(b"not ogg") is None


def test_timeline_lines():
    t0 = 1000.0
    rows = [(1002.0, {"k": "online", "chat": None}),
            (1002.5, {"k": "read", "chat": OWNER, "msg": 1}),
            (1013.0, {"k": "typing", "chat": OWNER, "sec": 9.5, "at": 1003.5}),
            (1013.1, {"k": "sent", "chat": OWNER, "n": 40}),
            (1005.0, {"k": "read", "chat": 555, "msg": 3})]            # другой чат — не наш
    lines = timeline_lines(rows, t0, OWNER)
    assert lines == ["+2с 🟢 в сети", "+2с 👁 прочитано", "+4с ⌨️ печатает 9.5 с", "+13с 💬 отправлено (40 симв.)"]


def test_fast_defaults(tmp_path):
    """Набор по умолчанию — быстрый: 6–9 симв/с, паузы между сообщениями персоны короткие, ждёт тишины собеседника 3–4 с."""
    eng, _ = make(tmp_path, [])
    assert eng.typing_cps == [6, 9] and eng.bubble_pause == [0.4, 1.2]
    assert eng.quiet_after_typing == [3, 4] and eng.burst_debounce == [3, 4] and eng.typing_max == 30


async def test_bubble_pause_from_config(tmp_path, slept):
    eng, ch = human(tmp_path, [ChatResult("раз\n\nдва", [], "x:y")])
    eng.bubble_pause = [0.0, 0.0]
    await eng.reply([msg(OWNER, "ну")])
    typing = statuses(eng, "typing")
    assert [t for _, t in ch.sent] == ["раз", "два"]
    assert typing[-1]["sec"] == pytest.approx(1.0, abs=0.01)    # «два» печатается минимум 1 с, пауза сверху — 0


def test_voice_hold_realtime_or_instant():
    from app.config import Config
    on, off = Config({}), Config({"voice": {"realtime": False}})
    assert hold_seconds(on, 8.0, 3.0) == pytest.approx(5.7)          # говорит в реальном времени — ждём остаток
    assert hold_seconds(on, 2.0, 5.0) == 0.0                          # синтез дольше самого голосового — сразу
    assert hold_seconds(off, 8.0, 0.5) == 0.0                         # realtime: false — сразу, как готово


async def test_typing_shown_while_thinking_is_credited_to_the_first_bubble(tmp_path, slept):
    """Модель думала долго и «печатает…» уже показывалось 6 с — первый пузырь печатается на 6 с меньше (не меньше 1 с):
    от его сообщения до ответа примерно одинаково при любом reasoning."""
    from app.engine import Ctx
    text = "слушай а ты вчера дошёл до дома нормально"       # 42 символа → 8.4 с при 5 симв/с
    eng, ch = human(tmp_path, [])

    class Typed:
        def stop(self):
            return 6.0
    m = msg(OWNER, "ну что")
    m.ts = time.time() - 300
    eng.last_inbound[OWNER] = m
    ctx = Ctx(eng, OWNER, "owner", OWNER, [m])
    ctx.report["ahead"] = Typed()
    await eng.deliver(ctx, text)
    assert statuses(eng, "typing")[0]["sec"] == pytest.approx(len(text) / 5 - 6, abs=0.01)
    ctx.report["ahead"] = Typed()
    await eng.deliver(ctx, "ок")
    assert statuses(eng, "typing")[-1]["sec"] == pytest.approx(1.0, abs=0.01)


async def test_v2_types_like_v1(tmp_path, slept):
    """v2 печатает так же, как v1: по длине текста, а не 1–2 с на любой пузырь."""
    from app.engine import Ctx
    text = "слушай а ты вчера дошёл до дома нормально"
    eng, ch = human(tmp_path, [])
    m = msg(OWNER, "ну что")
    m.ts = time.time() - 300
    eng.last_inbound[OWNER] = m
    ctx = Ctx(eng, OWNER, "owner", OWNER, [m])
    ctx.report["v2"] = True
    await eng.deliver(ctx, text)
    assert statuses(eng, "typing")[0]["sec"] == pytest.approx(len(text) / 5, abs=0.01)


async def test_no_type_ahead_in_groups(tmp_path):
    """В группе «печатает…» до решения модели не показываем: она может промолчать, а статус увидят все."""
    from app.engine import Ctx
    eng, ch = human(tmp_path, [])
    m = msg(OWNER, "ну что")
    eng.last_inbound[OWNER] = m
    assert eng._type_ahead(Ctx(eng, OWNER, "owner", OWNER, [m])) is not None   # личный чат — как раньше
    g = -100500
    mg = msg(OWNER, "ну что")
    mg.chat_id = g
    eng.last_inbound[g] = mg
    assert eng._type_ahead(Ctx(eng, g, "owner", OWNER, [mg])) is None


async def test_type_ahead_is_capped(tmp_path, monkeypatch):
    """Модель думала 40 с — «печатает…» показывали не дольше потолка, stop() отдаёт не больше потолка."""
    import app.engine as engine
    eng, ch = human(tmp_path, [])
    assert float(eng.cfg.get("chat.typeAheadMaxSec", 12)) == 12
    now = [1000.0]
    monkeypatch.setattr(engine.time, "time", lambda: now[0])
    shown = []

    async def show(chat_id, kind):
        shown.append(now[0])
    eng._show = show

    async def fake_sleep(sec, *a, **k):
        now[0] += sec
        await real(0)
    real = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    ahead = engine._Ahead(eng, OWNER, now[0])
    for _ in range(30):
        await real(0)
    now[0] += 40
    assert ahead.stop() == 12.0
    assert shown and max(shown) - shown[0] <= 12
    assert len(shown) <= 3
