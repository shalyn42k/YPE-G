"""Ход целиком: консольный канал + фейковая модель."""

from app.channels.base import Incoming
from app.channels.console import ConsoleChannel
from app.config import Config
from app.db import DB
from app.engine import Engine, Gate
from app.llm.base import ChatResult, ToolCall
from app.llm.router import LLM
from app.persona import Persona
from app.skills import Registry, build_tool, Hook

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
