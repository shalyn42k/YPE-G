"""The "brain" post of a turn (core/debug/thoughts.py): the thought of a v2 turn and the cost of both steps.

No network and no database: `post` is replaced by a capture, `_enabled` is forced on, the clock is fixed.
"""
from types import SimpleNamespace

import pytest

from core.debug import thoughts


class Cfg:
    def __init__(self, **kv):
        self.kv = kv
        self.owner_id = 1

    def get(self, key, default=None):
        return self.kv.get(key, default)

    def who(self, chat_id):
        return "Guest"

    def person(self, chat_id):
        return {}


def make_ctx(**cfg):
    return SimpleNamespace(cfg=Cfg(**cfg), service="", is_group=False, is_owner=False, chat_id=7, batch=[], report={})


@pytest.fixture
def sent(monkeypatch):
    """Capture of what the turn hook would post: a list of (text, full)."""
    got: list[tuple[str, str | None]] = []
    monkeypatch.setattr(thoughts, "post", lambda ctx, text, full=None, db=True, part="": got.append((text, full)))
    monkeypatch.setattr(thoughts, "_enabled", lambda ctx: True)
    monkeypatch.setattr(thoughts, "hm", lambda tz, ts=None: "12:00")
    return got


def run(report, **cfg):
    ctx = make_ctx(**cfg)
    ctx.report = report
    thoughts.turn_report(ctx, report)
    return ctx


THOUGHT = {"other": "asks about the weekend", "feel": "warm", "want": "to plan together", "form": "text",
           "length": "short", "reply_to": 42, "need": ["memory", "web"], "facts": ["F1"], "worth": 7,
           "answer": [41, 42], "task": True, "serious": True, "use": "joke", "scene": "нет"}
OPENAI = {"prompt_tokens": 1200, "completion_tokens": 80, "prompt_tokens_details": {"cached_tokens": 900}, "cost": 0.0006}
ANTHROPIC = {"input_tokens": 300, "output_tokens": 80, "cache_read_input_tokens": 1000}
SAY = {"prompt": 2000, "completion": 120, "cached": 1500, "cost": 0.0009}


def v1_report():
    return {"incoming": "hi there", "sent": ["hello!"], "usage": dict(SAY)}


# The post of a v1 turn, taken on the code before the change (report: v1_report()).
V1_SNAPSHOT = ("━━ 👤 Guest · 12:00 ━━\n\n✉️ Пришло: hi there\n\n🗨 Итог:\nhello!\n\n"
               "📊 2 000 ток. (кеш 1 500) → 120 · $0.0009")


def test_v1_post_is_unchanged(sent):
    run(v1_report())
    assert len(sent) == 1
    assert sent[0][0] == V1_SNAPSHOT
    assert sent[0][1] is None


def test_v2_post_shows_every_field_and_three_sums(sent):
    run({"incoming": "hi", "sent": ["hello"], "thought": THOUGHT, "usage_think": OPENAI, "usage": dict(SAY)})
    text = sent[0][0]
    for label in ("слышит", "чувствует", "хочет", "форма · длина", "отвечает на", "инструменты", "факты",
                  "стоит отправлять"):
        assert label in text
    for value in ("asks about the weekend", "warm", "to plan together", "text · short", "42", "memory, web", "F1", "7/10"):
        assert value in text
    assert text.index("🧠") < text.index("🗨")
    line = [x for x in text.split("\n") if x.startswith("📊")][0]
    assert "$0.0006" in line and "$0.0009" in line and "$0.0015" in line
    assert "мысль + сказать" in line and "всего" not in line


def test_long_field_is_whole_everywhere(sent):
    long = "x" * 500
    run({"sent": ["a"], "thought": {**THOUGHT, "feel": long, "use": "u" * 300}, "usage_think": OPENAI})
    text, full = sent[0]
    assert long in text and "u" * 300 in text
    assert full is None or long in full


def messages(n_lines=0, reasoning="", thought=None, sent_lines=None, **extra):
    """Run a v2 turn with `n_lines` result lines of 100 characters; return the parts the post went out in."""
    got: list[str] = []
    import pytest as _p
    mp = _p.MonkeyPatch()
    mp.setattr(thoughts, "post", lambda ctx, text, full=None, db=True, part="": got.append(text))
    mp.setattr(thoughts, "_enabled", lambda ctx: True)
    mp.setattr(thoughts, "hm", lambda tz, ts=None: "12:00")
    try:
        rep = {"incoming": "hi", "sent": sent_lines or [f"{i:04d} " + "w" * 95 for i in range(n_lines)], "thought": thought or THOUGHT,
               "usage_think": OPENAI, "usage": dict(SAY), **extra}
        if reasoning:
            rep["steps"] = [{"kind": "model", "reasoning": reasoning}]
        run(rep)
    finally:
        mp.undo()
    return got


FIELDS = {k: f"{k} " + "z" * 1000 for k in ("other", "feel", "want")}


def test_nine_thousand_characters_go_in_three_parts():
    parts = messages(n_lines=75, thought={**THOUGHT, **FIELDS})
    assert len(parts) == 3, [len(x) for x in parts]
    assert all(len(x) <= 3990 for x in parts)
    assert parts[0].startswith("━━") and "(продолжение" not in parts[0]
    assert parts[1].startswith("(продолжение 2/3)") and parts[2].startswith("(продолжение 3/3)")
    assert "📊" in parts[2] and not any("📊" in x for x in parts[:2])
    joined = "\n".join(parts)
    for v in FIELDS.values():                              # no thought field is torn apart
        assert any(v in x for x in parts), v[:10]
    assert joined.count("🗨") == 1


def test_thinking_of_3000_characters_is_whole_in_parts():
    think = "\n".join(f"{i:03d} " + "q" * 96 for i in range(30))          # 3000 characters of the model's own thinking
    parts = messages(n_lines=40, reasoning=think)
    assert len(parts) >= 2
    joined = "\n".join(parts)
    assert all(line in joined for line in think.split("\n"))


def test_huge_post_goes_in_five_parts_with_a_note():
    parts = messages(n_lines=250)
    assert len(parts) == 5 and all(len(x) <= 3990 for x in parts)
    assert "📊" in parts[-1]
    assert "ещё" in parts[-1] and "tools.brain" in parts[-1]
    assert not any("tools.brain" in x for x in parts[:-1])


def test_one_brain_event_with_the_whole_text(monkeypatch):
    import asyncio
    events, queue = [], asyncio.Queue()
    ctx = make_ctx()
    ctx.db = SimpleNamespace(event=lambda kind, **kw: events.append((kind, kw)))
    monkeypatch.setattr(thoughts, "_enabled", lambda c: True)
    monkeypatch.setattr(thoughts, "_bot", lambda: True)
    monkeypatch.setattr(thoughts, "hm", lambda tz, ts=None: "12:00")
    monkeypatch.setattr(thoughts, "_queue", queue)
    monkeypatch.setattr(thoughts, "_task", SimpleNamespace(done=lambda: False))
    rep = {"sent": [f"{i:04d} " + "w" * 95 for i in range(75)], "thought": {**THOUGHT, **FIELDS},
           "usage_think": OPENAI, "usage": dict(SAY), "steps": [{"kind": "model", "reasoning": "r" * 2500}]}
    ctx.report = rep
    thoughts.turn_report(ctx, rep)
    assert queue.qsize() >= 3
    assert len(events) == 1 and events[0][0] == "brain"
    text = events[0][1]["text"]
    assert "r" * 2500 in text and "📊" in text and "(продолжение" not in text
    assert all(v in text for v in FIELDS.values())


def test_a_failing_part_does_not_fail_the_turn(monkeypatch):
    calls = []

    def boom(ctx, text, full=None, db=True, part=""):
        calls.append(text)
        raise RuntimeError("no")
    monkeypatch.setattr(thoughts, "post", boom)
    monkeypatch.setattr(thoughts, "_enabled", lambda c: True)
    monkeypatch.setattr(thoughts, "hm", lambda tz, ts=None: "12:00")
    run({"sent": [f"{i:04d} " + "w" * 95 for i in range(75)], "thought": THOUGHT, "usage_think": OPENAI})
    assert len(calls) >= 2                                  # the others were still tried


def test_a_line_longer_than_a_message_is_cut_at_a_word():
    parts = messages(thought={**THOUGHT, "want": " ".join(["слово"] * 1500)})
    assert len(parts) >= 2 and all(len(x) <= 3990 for x in parts)
    assert all(not x.rstrip().endswith("сло") for x in parts)


def test_raw_usage_of_both_providers():
    assert thoughts._norm_usage(OPENAI) == {"prompt": 1200, "completion": 80, "cached": 900, "cost": 0.0006}
    assert thoughts._norm_usage(ANTHROPIC) == {"prompt": 300, "completion": 80, "cached": 1000, "cost": None}
    assert thoughts._norm_usage(SAY) == SAY                       # already folded: as is
    assert thoughts._norm_usage(None)["prompt"] == 0


def test_anthropic_usage_line_has_numbers_and_no_price(sent):
    run({"sent": ["a"], "thought": THOUGHT, "usage_think": ANTHROPIC, "usage": dict(SAY)})
    line = [x for x in sent[0][0].split("\n") if x.startswith("📊")][0]
    assert "300" in line and "1 000" in line and "$0.0009" in line
    assert "$0.0015" not in line and "мысль + сказать" not in line


def test_no_price_without_cost(sent):
    run({"sent": ["a"], "thought": THOUGHT, "usage_think": ANTHROPIC, "usage": {"prompt": 10, "completion": 2}})
    line = [x for x in sent[0][0].split("\n") if x.startswith("📊")][0]
    assert "$" not in line


def test_turn_without_say_step(sent):
    """The thought decided to stay silent: no `usage`, the thought and its cost are still posted."""
    run({"thought": {**THOUGHT, "form": "silence"}, "usage_think": OPENAI})
    text = sent[0][0]
    line = [x for x in text.split("\n") if x.startswith("📊")][0]
    assert "мысль:" in line and "сказать: не было" in line and "$0.0006" in line
    assert "мысль + сказать" not in line
    assert "слышит" in text


def _group_post(sent, events):
    """A group turn whose thought went silent with a low worth; `events` are (kind, data), newest first."""
    import json
    ctx = make_ctx(**{"behavior.groupWorthMin": 6})
    ctx.is_group = True
    rows = [(k, json.dumps(d) if isinstance(d, dict) else d) for k, d in events]
    ctx.db = SimpleNamespace(conn=SimpleNamespace(execute=lambda q, a: SimpleNamespace(fetchall=lambda: rows if "'worth_skip'" in q else [])))
    rep = {"t0": 99.0, "thought": {**THOUGHT, "form": "silence", "worth": 3}, "usage_think": OPENAI}
    ctx.report = rep
    thoughts.turn_report(ctx, rep)
    return sent[-1][0]


def test_worth_floor_mark_needs_the_event_of_this_turn(sent):
    skip = ("worth_skip", {"chat": 7, "worth": 3, "floor": 6})
    thought = ("thought", {"chat": 7})
    assert "ниже порога" not in _group_post(sent, [])                              # silence with a low worth, no event
    assert "ниже порога" not in _group_post(sent, [("worth_skip", {"chat": 8, "floor": 6})])   # another chat
    assert "ниже порога группы 6" in _group_post(sent, [skip, thought])
    assert "ниже порога" not in _group_post(sent, [thought, skip])                 # the event is from an earlier turn
    assert "ниже порога" not in _group_post(sent, [("worth_skip", "{broken")])     # a broken event: no mark, the post goes on


def test_english_brain(sent):
    run({"sent": ["a"], "thought": THOUGHT, "usage_think": OPENAI, "usage": dict(SAY)}, **{"debug.lang": "en"})
    text = sent[0][0]
    for word in ("Turn thought:", "heard:", "feels:", "wants:", "form · length:", "replies to:", "tools:", "facts:",
                 "worth sending: 7/10", "thought:", "say:", "thought + say:"):
        assert word in text
    assert "слышит" not in text and "мысль" not in text


def test_failed_think_step(sent):
    """`thought` is there, `usage_think` is not: the step failed. A line says so instead of empty fields."""
    run({"sent": ["a"], "thought": {"form": "text", "length": "", "other": "", "need": [], "worth": None},
         "usage": dict(SAY)})
    text = sent[0][0]
    assert "сбой шага «подумать»" in text
    assert "форма" not in text


def test_empty_thought_with_usage_is_not_shown(sent):
    run({"sent": ["a"], "thought": {"form": "text", "need": []}, "usage_think": OPENAI})
    assert "🧠" not in sent[0][0]


def test_garbage_thought_does_not_fail(sent):
    run({"sent": ["a"], "thought": {"form": "text", "need": None, "length": 3, "worth": 0}, "usage_think": {}})
    text = sent[0][0]
    assert "text · 3" in text and "0/10" in text


def test_usage_line_survives_the_total_cap(sent):
    run({"sent": ["w" * 5000], "thought": THOUGHT, "usage_think": OPENAI, "usage": dict(SAY),
         "steps": [{"kind": "model", "reasoning": "r" * 4000}]})
    assert all(len(x[0]) <= 3990 for x in sent)
    assert "📊" in sent[-1][0] and "$0.0015" in sent[-1][0]


# --- Telegram counts a message in UTF-16 units; a refused message is tried twice and logged -----------------
def u16(x: str) -> int:
    return len(x.encode("utf-16-le")) // 2


def test_limit_is_counted_in_utf16():
    def post_of(filler):
        return messages(sent_lines=[filler], thought={"form": "text"})
    base = u16(post_of("x")[0]) - 1                               # everything but the filler
    exact = post_of("x" * (3990 - base - 2) + "😀")                # emoji = 2 units, 3989 characters
    assert len(exact) == 1 and u16(exact[0]) == 3990
    over = post_of("x" * (3990 - base - 1) + "😀")                  # one unit more
    assert len(over) == 2


def test_emoji_lines_never_exceed_the_limit():
    parts = messages(sent_lines=["😀" * 500 for _ in range(12)] + ["😀" * 3000], thought={"form": "text"})
    assert len(parts) > 1 and all(u16(x) <= 3990 for x in parts)


class FakeResp:
    def __init__(self, status=200, data=None):
        self.status, self.data = status, data or {}

    async def json(self, content_type=None):
        return self.data


class FakeSession:
    """Scripted answers of Telegram: an Exception is raised, anything else is returned."""
    def __init__(self, script):
        self.script, self.sent = list(script), []

    async def post(self, url, json=None, data=None):
        self.sent.append(json["text"] if json else None)
        r = self.script.pop(0) if self.script else FakeResp()
        if isinstance(r, Exception):
            raise r
        return r


@pytest.fixture
def waits(monkeypatch):
    import asyncio
    log, real = [], asyncio.sleep

    async def fake(sec, *a, **k):
        log.append(sec)
        await real(0)
    monkeypatch.setattr(thoughts.asyncio, "sleep", fake)
    return log


def test_failed_part_is_retried_once(waits, caplog):
    import asyncio
    s = FakeSession([RuntimeError("boom")])
    with caplog.at_level("WARNING", logger="thoughts"):
        assert asyncio.run(thoughts._deliver(s, "u", {"text": "part"}, "2/3")) is True
    assert s.sent == ["part", "part"] and "2/3" in caplog.text


def test_rate_limit_waits_retry_after_but_at_most_30(waits):
    import asyncio
    for retry, expect in ((7, 7.0), (500, 30.0)):
        waits.clear()
        s = FakeSession([FakeResp(429, {"parameters": {"retry_after": retry}})])
        assert asyncio.run(thoughts._deliver(s, "u", {"text": "p"}, "1/2")) is True
        assert waits[0] == expect


def test_two_failures_are_logged_and_the_next_part_goes(waits, caplog, monkeypatch):
    import asyncio
    s = FakeSession([RuntimeError("a"), RuntimeError("b")])      # both tries of part 1 fail, part 2 passes

    class Sess:
        async def __aenter__(self):
            return s

        async def __aexit__(self, *a):
            return False
    monkeypatch.setattr(thoughts.aiohttp, "ClientSession", lambda **kw: Sess())
    monkeypatch.setenv("THOUGHTS_BOT_TOKEN", "t")

    async def go():
        monkeypatch.setattr(thoughts, "_queue", asyncio.Queue())
        for i, txt in enumerate(("one", "two"), 1):
            thoughts._queue.put_nowait(thoughts.Part(txt, f"{i}/2"))
        task = asyncio.create_task(thoughts._sender(1))
        for _ in range(50):
            await asyncio.sleep(0)
        task.cancel()
    with caplog.at_level("WARNING", logger="thoughts"):
        asyncio.run(go())
    assert s.sent == ["one", "one", "two"]
    assert "1/2" in caplog.text and "потеряна" in caplog.text


TOKEN = "bot123456789:" + "AAAA" + "b" * 31      # 35 characters after the colon


def test_mask_hides_a_bot_token():
    assert TOKEN[3:] not in thoughts.mask(f"https://api.telegram.org/{TOKEN}/sendMessage")
    assert TOKEN[3:] not in thoughts.mask(f"bad {TOKEN[3:]} here")
    assert "12:30" in thoughts.mask("at 12:30")


def test_bot_token_rule_leaves_ordinary_text():
    for text in ("see https://example.org/page:2024/notes-and-more-and-more-and-more", "id 1234567890:42 ok",
                 "ratio 1234567:short_tail", "at 2026-12-22 12:30:15"):
        assert thoughts.mask(text) == text


def test_error_with_the_request_address_leaves_no_token_in_the_log(waits, caplog):
    import asyncio
    s = FakeSession([ValueError(f"Invalid URL: https://api.telegram.org/{TOKEN}/sendMessage")] * 2)
    with caplog.at_level("DEBUG", logger="thoughts"):
        assert asyncio.run(thoughts._deliver(s, "u", {"text": "p"}, "1/1")) is False
    assert TOKEN[3:] not in caplog.text and "ValueError" in caplog.text


def test_sender_debug_log_has_no_token(waits, caplog, monkeypatch):
    import asyncio

    class Boom:
        async def post(self, url, json=None, data=None):
            raise ValueError(f"Invalid URL: {url}")

    class Sess:
        async def __aenter__(self):
            return Boom()

        async def __aexit__(self, *a):
            return False
    monkeypatch.setattr(thoughts.aiohttp, "ClientSession", lambda **kw: Sess())
    monkeypatch.setenv("THOUGHTS_BOT_TOKEN", TOKEN[3:])

    async def go():
        monkeypatch.setattr(thoughts, "_queue", asyncio.Queue())
        thoughts._queue.put_nowait((b"x", "cap"))          # a photo: sent without `_deliver`
        task = asyncio.create_task(thoughts._sender(1))
        for _ in range(20):
            await asyncio.sleep(0)
        task.cancel()
    with caplog.at_level("DEBUG", logger="thoughts"):
        asyncio.run(go())
    assert "ValueError" in caplog.text and TOKEN[3:] not in caplog.text


def test_safe_err_keeps_the_status_only():
    assert thoughts._safe_err(RuntimeError("telegram 429")) == "RuntimeError telegram 429"
    assert thoughts._safe_err(RuntimeError(f"x {TOKEN}")) == "RuntimeError"
