"""Дописано, пока шла мысль / печать: передумать всё вместе, неотвеченное не терять, ждать по смыслу."""
import asyncio

from app.llm.base import ChatResult
from tests.test_skills import OWNER, make, msg


class Script:
    """LLM, который на первом вызове «получает» новое сообщение от собеседника — как будто дописано, пока шла мысль."""
    def __init__(self, eng, results, extra=None, tools_first=None):
        self.eng, self.results, self.extra, self.reqs, self.n = eng, list(results), extra, [], 0
        self.tools_first = tools_first

    async def run(self, req, run_tool, role="chat", max_rounds=8, on_step=None):
        self.reqs.append(req)
        self.n += 1
        added = []
        if self.n == 1 and self.extra:
            for m in self.extra:
                await self.eng.on_message(m)
            if self.tools_first:
                added = [{"role": "assistant", "content": None,
                          "tool_calls": [{"id": "1", "type": "function", "function": {"name": self.tools_first, "arguments": "{}"}}]}]
        return self.results.pop(0), added


def _last_user(req):
    c = req.messages[-1]["content"]
    return c if isinstance(c, str) else " ".join(p.get("text", "") for p in c if isinstance(p, dict))


async def test_rethinks_with_whole_batch(tmp_path):
    eng, ch = make(tmp_path)
    eng.llm = Script(eng, [ChatResult("ответ на первое", [], "x:y"), ChatResult("ответ на всё", [], "x:y")],
                     extra=[msg(OWNER, "а ещё я сегодня уволился", mid=2)])
    await eng.reply([msg(OWNER, "короче слушай", mid=1)])
    texts = [t for _, t in ch.sent]
    assert "ответ на всё" in texts and "ответ на первое" not in texts
    assert eng.llm.n == 2 and "короче слушай" in _last_user(eng.llm.reqs[1]) and "уволился" in _last_user(eng.llm.reqs[1])
    assert not eng._pending.get(OWNER)
    await asyncio.sleep(0.05)
    assert [t for _, t in ch.sent].count("ответ на всё") == 1                 # таймер нового сообщения не отвечает второй раз


async def test_minor_followup_does_not_rethink(tmp_path):
    eng, ch = make(tmp_path)
    eng.llm = Script(eng, [ChatResult("ну давай", [], "x:y")], extra=[msg(OWNER, "ахах", mid=2)])
    await eng.reply([msg(OWNER, "пойдём гулять?", mid=1)])
    assert eng.llm.n == 1 and ("ну давай" in [t for _, t in ch.sent])


async def test_no_rethink_after_she_acted(tmp_path):
    eng, ch = make(tmp_path)
    eng.llm = Script(eng, [ChatResult("держи", [], "x:y")], extra=[msg(OWNER, "и ещё вопрос есть", mid=2)],
                     tools_first="sticker_send")
    await eng.reply([msg(OWNER, "скинь стикер", mid=1)])
    assert eng.llm.n == 1                                                    # стикер уже ушёл — не переигрываем


async def test_rethink_is_capped(tmp_path):
    eng, ch = make(tmp_path)

    class Endless(Script):
        async def run(self, req, run_tool, **kw):
            self.reqs.append(req)
            self.n += 1
            await self.eng.on_message(msg(OWNER, f"и ещё одно важное {self.n}", mid=10 + self.n))
            return ChatResult(f"ответ {self.n}", [], "x:y"), []
    eng.llm = Endless(eng, [])
    await eng.reply([msg(OWNER, "слушай", mid=1)])
    assert eng.llm.n == eng.max_rethinks + 1 and any(t.startswith("ответ") for _, t in ch.sent)


def test_unfinished_waits_longer():
    from app.engine import UNFINISHED
    assert UNFINISHED.search("короче") and UNFINISHED.search("я тут подумал,") and UNFINISHED.search("и")
    assert not UNFINISHED.search("пойдём гулять?") and not UNFINISHED.search("я дома")


async def test_unanswered_batch_carries_into_next_turn(tmp_path):
    eng, ch = make(tmp_path)
    eng.llm = Script(eng, [ChatResult("ответ на первое", [], "x:y"), ChatResult("ответ на оба", [], "x:y")])
    real = eng.deliver
    calls = {"n": 0}

    async def deliver(ctx, text):
        calls["n"] += 1
        if calls["n"] == 1:                                   # пока шла «печать», дописано — ни слова не ушло
            await eng.on_message(msg(OWNER, "а точнее я про работу", mid=2))
            ctx.report["unsent_whole"] = True
            return []
        return await real(ctx, text)
    eng.deliver = deliver
    await eng.reply([msg(OWNER, "мне грустно", mid=1)])
    t = eng._timers.get(OWNER)
    assert t is not None
    await asyncio.wait_for(t, 5)
    second = _last_user(eng.llm.reqs[1])
    assert "мне грустно" in second and "про работу" in second
    hist = " ".join(str(m.get("content")) for m in eng.db.history(OWNER))
    assert hist.count("мне грустно") == 1                       # первый ход в историю не записан — без дубля
    assert "ответ на оба" in [x for _, x in ch.sent]
