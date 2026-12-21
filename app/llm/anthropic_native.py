"""Прямой API Anthropic. Свой адаптер, а не OpenAI-совместимый слой,
потому что только так работает кеш промпта (cache_control) — это главная статья экономии."""
from __future__ import annotations

import os
from typing import Any

from anthropic import AsyncAnthropic

from .base import ChatRequest, ChatResult, ToolCall, parse_args, raise_llm


class AnthropicProvider:
    supports_tools = True
    supports_vision = True

    def __init__(self, name: str, cfg: dict[str, Any]):
        self.name = name
        self.cfg = cfg
        key = cfg.get("api_key") or os.environ.get(cfg.get("api_key_env", "ANTHROPIC_API_KEY"), "")
        self.client = AsyncAnthropic(api_key=key, base_url=cfg.get("base_url"),
                                     timeout=cfg.get("timeout", 90), max_retries=cfg.get("retries", 1))

    def build_payload(self, model: str, req: ChatRequest) -> dict:
        messages = to_anthropic(req.messages)
        # кеш: системный промпт + вся история до последнего сообщения
        if messages:
            last = messages[-1]["content"]
            if isinstance(last, list) and last:
                last[-1]["cache_control"] = {"type": "ephemeral"}
        payload: dict[str, Any] = {
            "model": model,
            "max_tokens": req.max_tokens,
            "system": [{"type": "text", "text": req.system, "cache_control": {"type": "ephemeral"}}],
            "messages": messages,
        }
        if req.temperature is not None:
            payload["temperature"] = req.temperature
        if req.tools:
            payload["tools"] = [{"name": t["name"], "description": t.get("description", ""),
                                 "input_schema": t.get("parameters") or {"type": "object", "properties": {}}}
                                for t in req.tools]
        return payload

    async def chat(self, model: str, req: ChatRequest) -> ChatResult:
        try:
            resp = await self.client.messages.create(**self.build_payload(model, req))
        except Exception as e:
            raise raise_llm(f"{self.name}:{model}: {e}", e) from e
        text, calls, thinking = [], [], []
        for b in resp.content:
            if b.type == "text":
                text.append(b.text)
            elif b.type == "tool_use":
                calls.append(ToolCall(id=b.id, name=b.name, arguments=parse_args(b.input)))
            elif b.type == "thinking":
                thinking.append(getattr(b, "thinking", ""))
        return ChatResult(text="".join(text), tool_calls=calls, model=f"{self.name}:{model}",
                          usage=resp.usage.model_dump() if resp.usage else {}, reasoning="\n".join(thinking))


def _content_blocks(content: Any) -> list[dict]:
    if content is None:
        return []
    if isinstance(content, str):
        return [{"type": "text", "text": content}] if content else []
    out = []
    for p in content:
        if p.get("type") == "text":
            out.append({"type": "text", "text": p["text"]})
        elif p.get("type") == "image_url":
            url = p["image_url"]["url"]
            if url.startswith("data:"):
                head, data = url.split(",", 1)
                media = head[5:].split(";")[0]
                out.append({"type": "image", "source": {"type": "base64", "media_type": media, "data": data}})
            else:
                out.append({"type": "image", "source": {"type": "url", "url": url}})
    return out


def to_anthropic(messages: list[dict]) -> list[dict]:
    """OpenAI-история → Anthropic: tool_calls → tool_use, role=tool → tool_result в user,
    подряд идущие сообщения одной роли склеиваются."""
    out: list[dict] = []

    def push(role: str, blocks: list[dict]):
        if not blocks:
            return
        if out and out[-1]["role"] == role:
            out[-1]["content"].extend(blocks)
        else:
            out.append({"role": role, "content": blocks})

    for m in messages:
        role = m["role"]
        if role == "system":
            push("user", [{"type": "text", "text": f"[система] {m.get('content') or ''}"}])
        elif role == "user":
            push("user", _content_blocks(m.get("content")))
        elif role == "assistant":
            blocks = _content_blocks(m.get("content"))
            for tc in m.get("tool_calls") or []:
                blocks.append({"type": "tool_use", "id": tc["id"], "name": tc["function"]["name"],
                               "input": parse_args(tc["function"].get("arguments"))})
            push("assistant", blocks)
        elif role == "tool":
            push("user", [{"type": "tool_result", "tool_use_id": m["tool_call_id"],
                           "content": str(m.get("content") or "")}])
    if out and out[0]["role"] != "user":
        out.insert(0, {"role": "user", "content": [{"type": "text", "text": "…"}]})
    return out
