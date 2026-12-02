"""GroqChatProvider — full conversation brain on Groq's OpenAI-compatible API.

Drop-in replacement for ClaudeHaikuProvider: same stream_chat() event
contract (TextDelta / ToolUseStart / ToolUseInputDelta / ToolUseEnd /
MessageEnd), same Anthropic-style inputs. Internally converts:

- tools:    Anthropic {name, description, input_schema}
            → OpenAI {type: "function", function: {..., parameters}}
- messages: Anthropic content blocks (tool_use / tool_result)
            → OpenAI assistant.tool_calls / role="tool" messages
- stream:   OpenAI SSE deltas → our event dataclasses

Unlike the arbiter's GroqProvider (single-shot, no tools), this one streams
and supports the full tool loop. No prompt caching — Groq has no
cache_control; the small/fast models make it a latency win regardless.
"""
from __future__ import annotations

import json
import re
import asyncio
from typing import AsyncIterator

import aiohttp
from loguru import logger
from .http import PooledHTTPProvider, cost_prefix_for

from .base import (
    LLMEvent,
    MessageEnd,
    TextDelta,
    ToolUseEnd,
    ToolUseInputDelta,
    ToolUseStart,
)

_DEFAULT_URL = "https://api.groq.com/openai/v1/chat/completions"

_STOP_REASON = {
    "stop": "end_turn",
    "tool_calls": "tool_use",
    "length": "max_tokens",
}


def _tools_to_openai(tools: list[dict] | None) -> list[dict] | None:
    if not tools:
        return None
    return [
        {
            "type": "function",
            "function": {
                "name": t["name"],
                "description": t.get("description", ""),
                "parameters": t.get("input_schema", {"type": "object"}),
            },
        }
        for t in tools
    ]


def _messages_to_openai(system: str, messages: list[dict]) -> list[dict]:
    """Anthropic-style history → OpenAI chat messages."""
    out: list[dict] = [{"role": "system", "content": system}]
    for m in messages:
        role, content = m.get("role"), m.get("content")
        if isinstance(content, str):
            out.append({"role": role, "content": content})
            continue
        # Block list: split into text / tool_use (assistant) / tool_result (user)
        text_parts: list[str] = []
        tool_calls: list[dict] = []
        tool_results: list[dict] = []
        for block in content or []:
            btype = block.get("type")
            if btype == "text":
                text_parts.append(block.get("text", ""))
            elif btype == "tool_use":
                tool_calls.append(
                    {
                        "id": block["id"],
                        "type": "function",
                        "function": {
                            "name": block["name"],
                            "arguments": json.dumps(block.get("input", {}), ensure_ascii=False),
                        },
                    }
                )
            elif btype == "tool_result":
                rc = block.get("content", "")
                if not isinstance(rc, str):
                    rc = json.dumps(rc, ensure_ascii=False)
                tool_results.append(
                    {
                        "role": "tool",
                        "tool_call_id": block.get("tool_use_id", ""),
                        "content": rc,
                    }
                )
        if role == "assistant":
            msg: dict = {"role": "assistant", "content": "".join(text_parts) or None}
            if tool_calls:
                msg["tool_calls"] = tool_calls
            out.append(msg)
        elif tool_results:
            out.extend(tool_results)
            # Any stray text alongside tool_results becomes a user message
            if text_parts:
                out.append({"role": "user", "content": "".join(text_parts)})
        else:
            out.append({"role": role, "content": "".join(text_parts)})
    return out


class GroqChatProvider(PooledHTTPProvider):
    cost_prefix = "groq_gpt_oss_120b"  # overridden per-model in __init__

    def __init__(
        self,
        api_key: str,
        model: str = "openai/gpt-oss-120b",
        max_tokens: int = 800,
        temperature: float = 0.7,
        base_url: str = _DEFAULT_URL,
        reasoning_effort: str | None = None,
        request_timeout_s: float = 12.0,
        reuse_connections: bool = False,
    ) -> None:
        # The deployment A/B measured lower latency with fresh Cerebras
        # connections. Keep pooling opt-in; other endpoints may benefit.
        super().__init__(reuse_connections=reuse_connections)
        self._api_key = api_key
        self.model = model
        self._max_tokens = max_tokens
        self._temperature = temperature
        # Any OpenAI-compatible /chat/completions endpoint works (Groq,
        # Cerebras, …) — same streaming shape, same tool_calls deltas.
        self._url = base_url
        self._reasoning_effort = reasoning_effort
        self._request_timeout_s = request_timeout_s
        self.cost_prefix = cost_prefix_for(base_url, model)

    async def stream_chat(
        self,
        system: str,
        messages: list[dict],
        tools: list[dict] | None = None,
    ) -> AsyncIterator[LLMEvent]:
        body: dict = {
            "model": self.model,
            "temperature": self._temperature,
            "max_completion_tokens": self._max_tokens,
            "stream": True,
            "stream_options": {"include_usage": True},
            # Curb gpt-oss's occasional degeneration into a repeated token
            # (e.g. "Well … … … …" filling the whole reply).
            "frequency_penalty": 0.5,
            "messages": _messages_to_openai(system, messages),
        }
        oai_tools = _tools_to_openai(tools)
        if oai_tools:
            body["tools"] = oai_tools
        if self._reasoning_effort:
            body["reasoning_effort"] = self._reasoning_effort
        elif "gpt-oss" in self.model.lower():
            body["reasoning_effort"] = "low"
        elif "qwen" in self.model.lower():
            body["reasoning_effort"] = "none"  # disable thinking — latency killer

        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
            "User-Agent": "echotwin/1.0",  # default python UA gets 403'd by Cloudflare
        }

        # Track streamed tool calls by OpenAI's positional index
        open_tools: dict[int, str] = {}  # index → tool_use_id
        finish_reason = "stop"
        usage: dict = {}

        # Retry loop covers two transient failure modes:
        # - 429 rate limits (free-tier RPM/TPM): wait per the body's
        #   "try again in Ns" hint, then re-request.
        # - Empty completions: gpt-oss occasionally finishes with zero content
        #   and no tool calls. Nothing has been yielded yet in that case, so a
        #   silent re-request (~200ms on Cerebras) is invisible to the user.
        max_retries = 1
        empty_retries = 1
        async with self.http_session() as http, asyncio.timeout(self._request_timeout_s):
            for attempt in range(max_retries + 1):
                emitted = False
                _degen_tail = ""
                async with http.post(
                    self._url, json=body, headers=headers,
                    timeout=aiohttp.ClientTimeout(total=self._request_timeout_s, sock_connect=3),
                ) as resp:
                    if resp.status == 429 and attempt < max_retries:
                        body_txt = await resp.text()
                        delay = 0.3
                        m = re.search(r"try again in ([\d.]+)s", body_txt)
                        if m:
                            delay = float(m.group(1)) + 0.3
                        if delay > 1.0:
                            raise RuntimeError("LLM rate limit exceeds conversational retry budget")
                        logger.warning(
                            f"[groq_chat] 429 rate-limited, retry {attempt + 1}/{max_retries} in {delay:.1f}s"
                        )
                        await asyncio.sleep(delay)
                        continue
                    if resp.status != 200:
                        raise RuntimeError(f"Groq HTTP {resp.status}: {await resp.text()}")
                    async for raw in resp.content:
                        line = raw.decode("utf-8", errors="replace").strip()
                        if not line.startswith("data: "):
                            continue
                        payload = line[6:]
                        if payload == "[DONE]":
                            break
                        chunk = json.loads(payload)
                        if chunk.get("usage"):
                            usage = chunk["usage"]
                        choices = chunk.get("choices") or []
                        if not choices:
                            continue
                        choice = choices[0]
                        if choice.get("finish_reason"):
                            finish_reason = choice["finish_reason"]
                        delta = choice.get("delta") or {}
                        if delta.get("content"):
                            # Degeneration guard: gpt-oss sometimes gets stuck
                            # emitting whitespace/ellipsis forever. If the tail
                            # is a long run with no letters/digits, stop the
                            # stream early rather than speak "… … … …".
                            chunk_txt = delta["content"]
                            _degen_tail += chunk_txt
                            if len(_degen_tail) > 30 and not re.search(r"[0-9A-Za-z一-鿿]", _degen_tail[-30:]):
                                logger.warning("[groq_chat] degenerate output (whitespace/ellipsis run) — cutting stream")
                                finish_reason = "stop"
                                break
                            if re.search(r"[0-9A-Za-z一-鿿]", chunk_txt):
                                _degen_tail = chunk_txt  # reset window on real content
                            emitted = True
                            yield TextDelta(text=chunk_txt)
                        for tc in delta.get("tool_calls") or []:
                            emitted = True
                            idx = tc.get("index", 0)
                            if idx not in open_tools:
                                tool_id = tc.get("id") or f"call_{idx}"
                                open_tools[idx] = tool_id
                                yield ToolUseStart(
                                    tool_use_id=tool_id,
                                    name=(tc.get("function") or {}).get("name", ""),
                                )
                            args = (tc.get("function") or {}).get("arguments")
                            if args:
                                yield ToolUseInputDelta(
                                    tool_use_id=open_tools[idx], partial_json=args
                                )
                if not emitted and attempt < empty_retries:
                    logger.warning(
                        f"[groq_chat] empty completion — retrying ({attempt + 1}/{empty_retries})"
                    )
                    continue
                break  # streamed successfully (or retries exhausted)

        for tool_id in open_tools.values():
            yield ToolUseEnd(tool_use_id=tool_id)

        yield MessageEnd(
            stop_reason=_STOP_REASON.get(finish_reason, finish_reason),
            input_tokens=usage.get("prompt_tokens", 0),
            output_tokens=usage.get("completion_tokens", 0),
        )
