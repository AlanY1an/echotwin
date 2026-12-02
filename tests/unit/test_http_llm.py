"""Exercise actual HTTP pooling, cancellation, SSE tools and retry bounds locally."""
import asyncio
import json
from contextlib import asynccontextmanager

from aiohttp import web
import pytest

from echotwin.providers.llm.groq_chat import GroqChatProvider
from echotwin.providers.llm.base import TextDelta, MessageEnd, ToolUseStart, ToolUseEnd


@asynccontextmanager
async def server(handler):
    app = web.Application()
    app.router.add_post("/chat", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    try:
        yield f"http://127.0.0.1:{runner.addresses[0][1]}/chat"
    finally:
        await runner.cleanup()


def sse(*chunks):
    return web.Response(text="".join("data: " + json.dumps(c) + "\n\n" for c in chunks)
                        + "data: [DONE]\n\n", content_type="text/event-stream")


async def test_reuses_transport_and_preserves_tool_usage():
    transports = []

    async def handler(request):
        transports.append(request.transport)
        return sse(
            {"choices": [{"delta": {"content": "Checking."}}]},
            {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "t1", "function":
                {"name": "get_time", "arguments": "{}"}}]}, "finish_reason": "tool_calls"}]},
            {"choices": [], "usage": {"prompt_tokens": 100, "completion_tokens": 10}},
        )

    async with server(handler) as url:
        provider = GroqChatProvider("test", base_url=url, reuse_connections=True)
        try:
            for _ in range(2):
                events = [e async for e in provider.stream_chat("system", [])]
                assert isinstance(events[0], TextDelta)
                assert any(isinstance(e, ToolUseStart) and e.name == "get_time" for e in events)
                assert isinstance(events[-2], ToolUseEnd)
                assert events[-1] == MessageEnd("tool_use", input_tokens=100, output_tokens=10)
            assert transports[0] is transports[1]
        finally:
            await provider.close()
        assert provider._http.closed


async def test_cancellation_does_not_close_pool():
    entered = asyncio.Event()
    release = asyncio.Event()
    count = 0

    async def handler(request):
        nonlocal count
        count += 1
        if count == 1:
            entered.set()
            await release.wait()
        return sse({"choices": [{"delta": {"content": "Hello!"}, "finish_reason": "stop"}]})

    async with server(handler) as url:
        provider = GroqChatProvider("test", base_url=url, reuse_connections=True)
        async def consume():
            return [e async for e in provider.stream_chat("system", [])]
        try:
            task = asyncio.create_task(consume())
            await asyncio.wait_for(entered.wait(), 1)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert not provider._http.closed
            assert (await consume())[0].text == "Hello!"
        finally:
            release.set()
            await provider.close()


async def test_long_rate_limit_fails_without_sleeping_or_retrying():
    calls = 0
    async def handler(request):
        nonlocal calls
        calls += 1
        return web.Response(status=429, text="Please try again in 8s")
    async with server(handler) as url:
        provider = GroqChatProvider("test", base_url=url)
        try:
            with pytest.raises(RuntimeError, match="retry budget"):
                async with asyncio.timeout(1):
                    _ = [e async for e in provider.stream_chat("system", [])]
            assert calls == 1
        finally:
            await provider.close()


async def test_request_deadline_bounds_stalled_provider():
    release = asyncio.Event()
    async def handler(request):
        await release.wait()
        return web.Response()
    async with server(handler) as url:
        provider = GroqChatProvider("test", base_url=url, request_timeout_s=.05)
        try:
            with pytest.raises(TimeoutError):
                _ = [e async for e in provider.stream_chat("system", [])]
        finally:
            release.set()
            await provider.close()


def test_same_model_on_different_hosts_charges_the_correct_vendor():
    from echotwin.cost.pricing import calc_cost
    cerebras = GroqChatProvider("test", model="gpt-oss-120b",
        base_url="https://api.cerebras.ai/v1/chat/completions")
    groq = GroqChatProvider("test", model="openai/gpt-oss-120b")
    assert calc_cost(cerebras.cost_prefix + "_input", 1_000_000) == .35
    assert calc_cost(groq.cost_prefix + "_input", 1_000_000) == .15
    assert calc_cost(cerebras.cost_prefix + "_output", 1_000_000) == .75
