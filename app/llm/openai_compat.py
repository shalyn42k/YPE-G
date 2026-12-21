"""Любой OpenAI-совместимый провайдер: OpenRouter, OpenAI, DeepSeek, Gemini, Groq,
а также локальные Ollama / LM Studio / llama.cpp / vLLM (у них тот же API по base_url)."""
from __future__ import annotations

import copy
import os
from typing import Any

from openai import AsyncOpenAI

from .base import ChatRequest, ChatResult, LLMError, ToolCall, parse_args, raise_llm


class OpenAICompatProvider:
    def __init__(self, name: str, cfg: dict[str, Any]):
        self.name = name
        self.cfg = cfg
        key = cfg.get("api_key") or os.environ.get(cfg.get("api_key_env", ""), "") or "none"
        self.client = AsyncOpenAI(
            api_key=key,
            base_url=cfg.get("base_url"),
            timeout=cfg.get("timeout", 90),
            max_retries=cfg.get("retries", 1),
            default_headers=cfg.get("headers") or None,
        )
        # у локальных моделей tool calling бывает не всегда — выключается в конфиге
        self.supports_tools = cfg.get("tools", True)
        self.supports_vision = cfg.get("vision", True)
        # OpenRouter + модели Anthropic/Gemini: явная разметка кеша на системном промпте
        self.cache_control = cfg.get("cache_control", "auto")
        self.is_openrouter = "openrouter.ai" in (cfg.get("base_url") or "")

    def _use_cache_control(self, model: str) -> bool:
        if self.cache_control is True:
            return True
        if self.cache_control == "auto":
            return self.is_openrouter and model.startswith(("anthropic/", "google/gemini"))
        return False

    def build_payload(self, model: str, req: ChatRequest) -> dict:
        if self._use_cache_control(model):
            system: Any = [{"type": "text", "text": req.system, "cache_control": {"type": "ephemeral"}}]
        else:
            system = req.system
        messages = [{"role": "system", "content": system}, *copy.deepcopy(req.messages)]
        if not self.supports_vision:
            messages = [_strip_images(m) for m in messages]
        payload: dict[str, Any] = {"model": model, "messages": messages, "max_tokens": req.max_tokens}
        if req.temperature is not None:
            payload["temperature"] = req.temperature
        if req.tools and self.supports_tools:
            payload["tools"] = [{"type": "function", "function": t} for t in req.tools]
        extra = dict(self.cfg.get("extra_body") or {})
        per_model = (self.cfg.get("models") or {}).get(model) or {}
        extra.update(per_model.get("extra_body") or {})
        if req.reasoning:
            if self.name == "openrouter" or "openrouter.ai" in str(self.cfg.get("base_url", "")):
                extra["reasoning"] = {"enabled": False} if req.reasoning == "none" else {"effort": req.reasoning}
            elif req.reasoning != "none" and self.cfg.get("reasoning_param", self.name == "openai"):
                payload["reasoning_effort"] = req.reasoning
        if extra:
            payload["extra_body"] = extra
        return payload

    async def chat(self, model: str, req: ChatRequest) -> ChatResult:
        payload = self.build_payload(model, req)
        extra_body = payload.pop("extra_body", None)
        try:
            resp = await self.client.chat.completions.create(**payload, extra_body=extra_body)
        except Exception as e:  # сеть, 4xx/5xx — наверх, там решат про запасную модель
            raise raise_llm(f"{self.name}:{model}: {e}", e) from e
        if not resp.choices:
            raise LLMError(f"{self.name}:{model}: пустой ответ")
        msg = resp.choices[0].message
        calls = [ToolCall(id=tc.id or f"call_{i}", name=tc.function.name, arguments=parse_args(tc.function.arguments),
                          extra=(getattr(tc, "model_extra", None) or {}).get("extra_content") or {})
                 for i, tc in enumerate(msg.tool_calls or [])]
        usage = resp.usage.model_dump() if resp.usage else {}
        reasoning = getattr(msg, "reasoning", None) or getattr(msg, "reasoning_content", None) or ""
        return ChatResult(text=msg.content or "", tool_calls=calls, model=f"{self.name}:{model}",
                          usage=usage, reasoning=reasoning, finish=resp.choices[0].finish_reason or "")


def _strip_images(m: dict) -> dict:
    c = m.get("content")
    if isinstance(c, list):
        parts = [p for p in c if p.get("type") != "image_url"]
        dropped = len(c) - len(parts)
        if dropped:
            parts.append({"type": "text", "text": f"[{dropped} изображ. — эта модель картинки не видит]"})
        return {**m, "content": parts}
    return m
