"""Общие типы слоя моделей.

Внутренний формат истории — как у OpenAI Chat Completions (role/content/tool_calls/tool_call_id),
потому что его понимают почти все: OpenRouter, OpenAI, DeepSeek, Gemini (OpenAI-совместимый
endpoint), Groq, а из локальных — Ollama, LM Studio, llama.cpp server, vLLM.
Anthropic переводится своим адаптером (ради нормального кеша промпта).
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]
    # что провайдер просит вернуть вместе с вызовом (Gemini 3: extra_content.google.thought_signature — без неё 400)
    extra: dict[str, Any] = field(default_factory=dict)

    def to_openai(self) -> dict:
        d = {"id": self.id, "type": "function",
             "function": {"name": self.name, "arguments": json.dumps(self.arguments, ensure_ascii=False)}}
        if self.extra:
            d["extra_content"] = self.extra
        return d


@dataclass
class ChatRequest:
    # стабильная часть системного промпта — кешируется (персона, стиль, постоянные правила)
    system: str
    # история в формате OpenAI
    messages: list[dict]
    # инструменты: [{"name", "description", "parameters"(JSON Schema)}]
    tools: list[dict] = field(default_factory=list)
    max_tokens: int = 1500
    temperature: float | None = None
    # сколько модели «думать» перед ответом: None — по умолчанию модели/роли; "none" | "low" | "medium" | "high".
    # Важно: размышление тратит тот же max_tokens — при малом лимите ответ бывает пустым.
    reasoning: str | None = None


@dataclass
class ChatResult:
    text: str
    tool_calls: list[ToolCall]
    model: str
    usage: dict = field(default_factory=dict)
    reasoning: str = ""
    ref: str = ""          # "провайдер:модель" из конфига, которой ответили
    finish: str = ""       # finish_reason провайдера ("length" — ответ оборван лимитом токенов)
    failed: list = field(default_factory=list)   # звенья цепочки, упавшие до этого ответа: [{"model", "error", "timeout"}] (без текста ошибки)

    def assistant_message(self) -> dict:
        """Сообщение ассистента для истории (формат OpenAI)."""
        msg: dict[str, Any] = {"role": "assistant", "content": self.text or None}
        if self.tool_calls:
            msg["tool_calls"] = [tc.to_openai() for tc in self.tool_calls]
        return msg


class LLMError(Exception):
    timeout = False         # the provider gave up waiting (journal: llm_error timeout)
    cause_name = ""         # class name of the provider exception under it (never its text)

    def __init__(self, *args):
        super().__init__(*args)
        self.failed: list = []       # the links of the chain that failed: [{"model", "error", "timeout"}], no provider text


def raise_llm(msg: str, cause: Exception) -> "LLMError":
    """LLMError over a provider exception; `timeout` is set when that exception is a timeout (by its class family)."""
    err = LLMError(msg)
    err.cause_name = type(cause).__name__
    err.timeout = isinstance(cause, TimeoutError) or any("Timeout" in c.__name__ for c in type(cause).__mro__)
    return err


class Provider(Protocol):
    name: str
    supports_tools: bool
    supports_vision: bool

    async def chat(self, model: str, req: ChatRequest) -> ChatResult: ...


def parse_args(raw: Any) -> dict:
    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    try:
        val = json.loads(raw)
        return val if isinstance(val, dict) else {"value": val}
    except json.JSONDecodeError:
        return {"_raw": raw}
