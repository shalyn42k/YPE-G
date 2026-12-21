"""Выбор провайдера по ссылке на модель вида "провайдер:модель" + цикл инструментов.

Пользователю достаточно положить ключ в .env и написать в конфиге, например:
  "models": {"chat": "anthropic:claude-sonnet-5-5"}
  "models": {"chat": "ollama:qwen3:8b"}              # локально, без ключа
  "models": {"chat": "openrouter:deepseek/deepseek-v4.1-flash"}
Свой провайдер (любой OpenAI-совместимый сервер) — секция "providers" в конфиге.
"""
from __future__ import annotations

import dataclasses

import json
import logging
import os
from typing import Any, Awaitable, Callable

from .anthropic_native import AnthropicProvider
from .base import ChatRequest, ChatResult, LLMError, Provider, ToolCall
from .openai_compat import OpenAICompatProvider

log = logging.getLogger("llm")

# встроенные пресеты: ключ — из переменной окружения, адрес — стандартный
PRESETS: dict[str, dict[str, Any]] = {
    "openrouter": {"type": "openai", "base_url": "https://openrouter.ai/api/v1", "api_key_env": "OPENROUTER_API_KEY"},
    "openai":     {"type": "openai", "api_key_env": "OPENAI_API_KEY"},
    "anthropic":  {"type": "anthropic", "api_key_env": "ANTHROPIC_API_KEY"},
    "gemini":     {"type": "openai", "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/",
                   "api_key_env": "GEMINI_API_KEY"},
    "deepseek":   {"type": "openai", "base_url": "https://api.deepseek.com", "api_key_env": "DEEPSEEK_API_KEY"},
    "groq":       {"type": "openai", "base_url": "https://api.groq.com/openai/v1", "api_key_env": "GROQ_API_KEY"},
    "mistral":    {"type": "openai", "base_url": "https://api.mistral.ai/v1", "api_key_env": "MISTRAL_API_KEY"},
    # локальные (из докера хост виден как host.docker.internal)
    "ollama":     {"type": "openai", "base_url": "http://host.docker.internal:11434/v1", "api_key": "ollama"},
    "lmstudio":   {"type": "openai", "base_url": "http://host.docker.internal:1234/v1", "api_key": "lmstudio"},
    "llamacpp":   {"type": "openai", "base_url": "http://host.docker.internal:8080/v1", "api_key": "none"},
    "vllm":       {"type": "openai", "base_url": "http://host.docker.internal:8000/v1", "api_key": "none"},
}

ToolRunner = Callable[[ToolCall], Awaitable[str]]


def split_ref(ref: str) -> tuple[str, str]:
    """"ollama:qwen3:8b" → ("ollama", "qwen3:8b") — делим только по первому двоеточию."""
    if ":" not in ref:
        raise ValueError(f"модель должна быть вида провайдер:модель, а не {ref!r}")
    p, m = ref.split(":", 1)
    return p, m


# роль без своей модели берёт модель родителя. media — только задачи без чужой переписки (см. models.media)
ROLE_PARENT = {"media": ("vision",)}

class LLM:
    def __init__(self, providers_cfg: dict[str, dict], models_cfg: dict[str, Any], defaults: dict[str, Any] | None = None):
        self.providers_cfg = providers_cfg or {}
        self.models_cfg = models_cfg or {}
        self.defaults = defaults or {}
        self._providers: dict[str, Provider] = {}
        self.on_event: Callable[..., None] | None = None   # (kind, **data) — движок подключает запись в базу

    def provider(self, name: str) -> Provider:
        if name not in self._providers:
            cfg = {**PRESETS.get(name, {}), **self.providers_cfg.get(name, {})}
            if not cfg:
                raise LLMError(f"неизвестный провайдер {name!r}: добавь его в providers")
            kind = cfg.get("type", "openai")
            if kind == "anthropic":
                self._providers[name] = AnthropicProvider(name, cfg)
            elif kind == "openai":
                self._providers[name] = OpenAICompatProvider(name, cfg)
            else:
                raise LLMError(f"провайдер {name}: неизвестный type {kind!r}")
        return self._providers[name]

    def missing_key(self, ref: str) -> str | None:
        """Переменная окружения с ключом, если для модели ref ключ нужен, а его нет; иначе None."""
        try:
            pname, _ = split_ref(ref)
        except ValueError:
            return None
        cfg = {**PRESETS.get(pname, {}), **self.providers_cfg.get(pname, {})}
        if not cfg or cfg.get("api_key"):
            return None
        env = cfg.get("api_key_env") or ("ANTHROPIC_API_KEY" if cfg.get("type") == "anthropic" else None)
        return env if env and not os.environ.get(env) else None

    def refs(self, role: str) -> list[str]:
        """Цепочка моделей для роли: основная, затем fallback."""
        main = self.models_cfg.get(role)
        for parent in ROLE_PARENT.get(role, ()):            # media → vision → chat
            main = main or self.models_cfg.get(parent)
        main = main or self.models_cfg.get("chat")
        chain = [main, *(self.models_cfg.get("fallback") or [])]
        return [r for i, r in enumerate(chain) if r and r not in chain[:i]]

    async def chat(self, req: ChatRequest, role: str = "chat", prefer: str | None = None) -> ChatResult:
        errors, timeouts, failed = [], [], []
        if req.reasoning is None:   # llm.reasoning: {"chat": "medium", "service": "low", "vision": "low"}
            r = (self.defaults.get("reasoning") or {}).get(role)
            if r:
                req = dataclasses.replace(req, reasoning=r)
        chain = self.refs(role)
        if prefer in chain:   # внутри хода держимся модели, которая уже ответила
            chain = [prefer] + [r for r in chain if r != prefer]
        for ref in chain:
            pname, model = split_ref(ref)
            try:
                prov = self.provider(pname)
                r = req if prov.supports_tools else ChatRequest(**{**req.__dict__, "tools": []})
                res = await prov.chat(model, r)
                if not res.text and not res.tool_calls and r.reasoning != "none":
                    # модель «продумала» весь лимит токенов и ничего не сказала — повтор без размышлений
                    log.warning("модель %s вернула пустой ответ (размышления съели лимит) — повторяю без размышлений", ref)
                    res = await prov.chat(model, dataclasses.replace(r, reasoning="none"))
                res.ref = ref
                res.failed = failed
                if res.finish == "length" and self.on_event:   # обрыв по лимиту токенов — только видно, поведение прежнее
                    self.on_event("truncated", role=role, model=ref)
                return res
            except LLMError as e:
                log.warning("модель %s не ответила: %s", ref, e)
                errors.append(str(e))
                timeouts.append(e.timeout)
                failed.append({"model": ref, "error": e.cause_name or type(e).__name__, "timeout": bool(e.timeout)})
        err = LLMError("; ".join(errors) or "нет моделей в конфиге")
        err.timeout = bool(timeouts) and all(timeouts)      # every model in the chain timed out
        err.failed = failed
        raise err

    async def run(self, req: ChatRequest, run_tool: ToolRunner, role: str = "chat",
                  max_rounds: int = 8, on_step: Callable[[dict], None] | None = None) -> tuple[ChatResult, list[dict]]:
        """Цикл: модель → инструменты → модель … Возвращает финальный ответ и
        новые сообщения для истории (ассистент + результаты инструментов)."""
        added: list[dict] = []
        messages = list(req.messages)
        result: ChatResult | None = None
        prefer = None
        for _ in range(max_rounds):
            result = await self.chat(ChatRequest(**{**req.__dict__, "messages": list(messages)}), role, prefer)
            prefer = result.ref
            amsg = result.assistant_message()
            added.append(amsg)
            messages.append(amsg)
            if on_step:
                on_step({"kind": "model", "text": result.text, "reasoning": result.reasoning,
                         "tools": [(c.name, c.arguments) for c in result.tool_calls], "usage": result.usage,
                         "model": result.model, "failed": result.failed})
            if not result.tool_calls:
                return result, added
            for call in result.tool_calls:
                try:
                    out = await run_tool(call)
                except Exception as e:  # инструмент упал — модель узнаёт об этом и решает сама
                    log.exception("инструмент %s упал", call.name)
                    out = f"Ошибка инструмента: {e}"
                tmsg = {"role": "tool", "tool_call_id": call.id, "content": out if isinstance(out, str) else json.dumps(out, ensure_ascii=False)}
                added.append(tmsg)
                messages.append(tmsg)
                if on_step:
                    on_step({"kind": "tool", "name": call.name, "args": call.arguments, "result": tmsg["content"]})
        assert result is not None
        return result, added
