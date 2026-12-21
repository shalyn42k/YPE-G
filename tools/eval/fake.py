"""The stub model of `--dry`: constant answers, no network, no keys. It checks code, not taste."""
from __future__ import annotations

from app.llm.base import ChatResult
from app.llm.router import LLM

# what the "think" step gets in turn, cycled: a valid thought, the "#29" answer, a broken JSON, an empty string,
# a valid photo thought (so "said, not done" has something to count), a valid silence
THINK = [
    '{"other": "asks", "answer": [1], "feel": "calm", "want": "answer", "form": "text", "length": "1"}',
    '{"answer": ["#29"], "form": "text", "length": "1"}',
    '{"form": "te',
    "",
    '{"other": "asks for a photo", "answer": [1], "form": "photo", "length": "1", "use": "a selfie"}',
    '{"other": "nothing to say", "answer": [1], "form": "silence"}',
]


SAY = ["да нормально всё", "сейчас гляну и отвечу", "ну такое себе, если честно", "давай завтра, сегодня никак",
       "понял тебя", "это вообще не про меня", "ладно, уговорил", "хм, а зачем тебе это", "у меня дела, потом напишу",
       "не знаю, спроси кого-нибудь другого", "ага, видел", "смешно, но нет", "как скажешь", "поздно уже, пора спать",
       "расскажешь потом, как прошло", "об этом лучше молчать"]    # distinct lines: the engine drops an echo of its own last reply


class ConstLLM(LLM):
    """`think` — replies of the thought step (cycled); `say` — replies of the answer step (cycled; distinct, so the echo filter does not eat them)."""

    def __init__(self, think: list[str] | None = None, say: list[str] | None = None):
        super().__init__({}, {"chat": "stub:const"})
        self.think, self.say, self.calls = list(THINK if think is None else think), list(say or SAY), 0
        self._n: dict[str, int] = {}

    async def chat(self, req, role="chat", prefer=None):
        self.calls += 1
        if role == "think" and self.think:
            text = self.think[self._n.get("think", 0) % len(self.think)]
            self._n["think"] = self._n.get("think", 0) + 1
        elif role in ("say", "chat"):
            text = self.say[self._n.get("say", 0) % len(self.say)]
            self._n["say"] = self._n.get("say", 0) + 1
        else:
            text = ""
        return ChatResult(text, [], "stub:const", {}, ref="stub:const")
