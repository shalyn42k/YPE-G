"""Ход целиком: консольный канал + фейковая модель."""

import json
import re
from pathlib import Path

import pytest

from app.channels.base import Incoming
from app.channels.console import ConsoleChannel
from app.config import Config
from app.db import DB
from app.engine import Ctx, Engine, Gate
from app.llm.base import ChatResult, ToolCall
from app.llm.router import LLM
from app.persona import Persona
from app.skills import Registry, build_tool, Hook, discover, hook

OWNER, GUEST, STRANGER = 100, 200, 300


class ScriptLLM(LLM):
    def __init__(self, script):
        super().__init__({}, {"chat": "x:y"})
        self.script, self.reqs = list(script), []

    async def chat(self, req, role="chat", prefer=None):
        self.reqs.append(req)
        return self.script.pop(0)


async def secret(ctx) -> str:
    """Рабочий инструмент только для владельца."""
    return "секрет"


def make(tmp_path, script, hooks=None):
    (tmp_path / "SOUL.md").write_text("Ты Аня.")
    cfg = Config({"owner": {"id": OWNER, "name": "Друг"}, "persona": {"name": "Аня"},
                  "people": {"guests": {str(GUEST): {"name": "Петя"}}},
                  "chat": {"debounceSec": 0, "humanDelay": False}})
    reg = Registry()
    reg.tools["secret"] = build_tool(secret, {"access": "owner", "name": "secret", "description": None})
    for h in hooks or []:
        reg.hooks.setdefault(h.point, []).append(h)
    ch = ConsoleChannel(OWNER, out=open("/dev/null", "w"))
    eng = Engine(cfg, DB(tmp_path / "e.db"), ScriptLLM(script), Persona(tmp_path), reg, ch)
    return eng, ch


def msg(sender, text, mid=1):
    return Incoming(chat_id=sender, sender_id=sender, text=text, msg_id=mid)


async def test_owner_turn_bubbles_and_history(tmp_path, monkeypatch):
    eng, ch = make(tmp_path, [ChatResult("привет\n\nкак дела", [], "x:y")])
    await eng.reply([msg(OWNER, "хай")])
    assert [t for _, t in ch.sent] == ["привет", "как дела"]
    req = eng.llm.reqs[0]
    assert "Ты Аня." in req.system
    assert "[hidden notes" in req.messages[-1]["content"]          # пометки только в ходе
    hist = eng.db.history(OWNER)
    assert "[hidden notes" not in hist[0]["content"]                # …но не в истории (кеш)
    assert [t["name"] for t in req.tools] == ["secret"]


async def test_stranger_ignored(tmp_path):
    eng, ch = make(tmp_path, [])
    await eng.on_message(msg(STRANGER, "привет"))
    assert eng.db.recent_messages(STRANGER) == [] and not eng._pending


async def test_guest_cannot_use_owner_tool(tmp_path, monkeypatch):
    eng, ch = make(tmp_path, [ChatResult("", [ToolCall("c", "secret", {})], "x:y"), ChatResult("не", [], "x:y")])
    await eng.reply([msg(GUEST, "дай секрет")])
    assert eng.llm.reqs[0].tools == []                                  # гостю инструмент даже не показан
    tool_msg = [m for m in eng.db.history(GUEST) if m["role"] == "tool"][0]
    assert "Not available" in tool_msg["content"]                              # и вызов в лоб отклонён
    assert "Петя: " in eng.llm.reqs[0].messages[-1]["content"]


async def test_no_reply_and_gate(tmp_path, monkeypatch):
    eng, ch = make(tmp_path, [ChatResult("NO_REPLY", [], "x:y")])
    assert await eng.reply([msg(OWNER, "ок")]) == [] and ch.sent == []
    gate = Hook("gate", lambda ctx, batch: Gate("спит", "ммм… сплю"))
    (tmp_path / "g").mkdir()
    eng2, ch2 = make(tmp_path / "g", [], hooks=[gate])
    await eng2.reply([msg(OWNER, "эй")])
    assert [t for _, t in ch2.sent] == ["ммм… сплю"] and eng2.llm.reqs == []


async def test_service_turn(tmp_path, monkeypatch):
    eng, ch = make(tmp_path, [ChatResult("скучно мне", [], "x:y")])
    sent = await eng.service_turn(OWNER, "напиши первой, если хочешь")
    assert sent == ["скучно мне"]
    last = eng.llm.reqs[0].messages[-1]["content"]
    assert "[Service note" in last and "напиши первой, если хочешь" in last


# --- один обёрточный вызов хуков: упавший хук не роняет ход ---------------------------
def _boom(ctx, *a):
    raise RuntimeError("сломан")


def _errors(eng):
    return [json.loads(r["data"]) for r in eng.db.events("hook_error")]


@pytest.mark.parametrize("point", ["gate", "flags", "notes", "system", "outgoing", "turn_done"])
async def test_failed_hook_does_not_break_turn(tmp_path, point):
    eng, ch = make(tmp_path, [ChatResult("привет", [], "x:y")], hooks=[Hook(point, _boom, 1, "tests.boom")])
    await eng.reply([msg(OWNER, "хай")])
    assert [t for _, t in ch.sent] == ["привет"]
    assert [e["point"] for e in _errors(eng)] == [point] and _errors(eng)[0]["safety"] is False


async def test_failed_incoming_hook_is_logged_and_message_kept(tmp_path):
    eng, ch = make(tmp_path, [], hooks=[Hook("incoming", _boom, 1, "tests.boom")])
    await eng.on_message(msg(OWNER, "хай"))
    assert [e["point"] for e in _errors(eng)] == ["incoming"]
    assert eng.db.recent_messages(OWNER, 1)[0]["text"] == "хай"           # сообщение записано, как и раньше


async def test_failed_safety_outgoing_suppresses_text(tmp_path):
    eng, ch = make(tmp_path, [], hooks=[Hook("outgoing", _boom, 1, "tests.boom", safety=True)])
    assert await eng.deliver(Ctx(eng, OWNER, "owner", OWNER, []), "текст") == [] and ch.sent == []
    assert _errors(eng)[0]["safety"] is True
    assert [json.loads(r["data"])["by"] for r in eng.db.events("suppressed")] == ["_boom"]


async def test_failed_plain_outgoing_lets_text_through(tmp_path):
    eng, ch = make(tmp_path, [], hooks=[Hook("outgoing", _boom, 1, "tests.boom")])
    assert await eng.deliver(Ctx(eng, OWNER, "owner", OWNER, []), "текст") == ["текст"]
    assert not eng.db.events("suppressed")


async def test_failed_hook_event_write_does_not_drop_the_turn(tmp_path):
    """Запись события hook_error сама упала (база занята, диск) — исключение не уходит наружу, правило то же."""
    eng, ch = make(tmp_path, [], hooks=[Hook("outgoing", _boom, 1, "tests.boom")])
    real = eng.db.event

    def event(kind, **kw):
        if kind == "hook_error":
            raise RuntimeError("база недоступна")
        return real(kind, **kw)
    eng.db.event = event
    ctx = Ctx(eng, OWNER, "owner", OWNER, [])
    assert await eng.deliver(ctx, "текст") == ["текст"]
    eng.reg.hooks["outgoing"] = [Hook("outgoing", _boom, 1, "tests.boom", safety=True)]
    assert await eng.deliver(ctx, "текст") == []


async def test_failed_safety_gate_stops_turn_silently(tmp_path):
    eng, ch = make(tmp_path, [ChatResult("привет", [], "x:y")], hooks=[Hook("gate", _boom, 1, "tests.boom", safety=True)])
    assert await eng.reply([msg(OWNER, "хай")]) == [] and ch.sent == [] and eng.llm.reqs == []
    assert [json.loads(r["data"])["reason"] for r in eng.db.events("gate")] == ["hook_error"]


async def test_failed_plain_gate_does_not_stop(tmp_path):
    eng, ch = make(tmp_path, [ChatResult("привет", [], "x:y")], hooks=[Hook("gate", _boom, 1, "tests.boom")])
    await eng.reply([msg(OWNER, "хай")])
    assert [t for _, t in ch.sent] == ["привет"] and not eng.db.events("gate")


def test_safety_only_for_gate_and_outgoing():
    with pytest.raises(ValueError):
        hook("notes", safety=True)
    hook("gate", safety=True)
    hook("outgoing", safety=True)


def test_safety_hooks_are_exactly_the_named_eight():
    reg = discover("core")
    got = {(p, h.func.__name__) for p, hs in reg.hooks.items() for h in hs if h.safety}
    assert got == {("outgoing", n) for n in ("no_tool_markup", "no_thinking", "no_notes", "no_leak")} | \
        {("gate", n) for n in ("ignored", "rate_limit", "ping_pong", "group_gate")}


def test_hooks_are_called_only_through_hook_wrapper():
    """Хуки зовёт одна функция _hook: нигде в app/ нет «_call(h.func», кроме её тела."""
    for f in sorted(Path(__file__).resolve().parent.parent.joinpath("app").glob("*.py")):
        src = f.read_text(encoding="utf-8")
        if f.name == "engine.py":
            src = re.sub(r"async def _hook\(.*?(?=\n\n\n)", "", src, flags=re.S)
        assert "_call(h.func" not in src, f.name
