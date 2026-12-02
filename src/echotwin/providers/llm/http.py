"""A provider-owned HTTP pool shared by conversation turns and speculation."""
from contextlib import asynccontextmanager
from urllib.parse import urlparse

import aiohttp

from .base import LLMProvider


def cost_prefix_for(base_url: str, model: str) -> str:
    host = urlparse(base_url).hostname
    vendor = {"api.cerebras.ai": "cerebras", "api.groq.com": "groq"}.get(host, "compatible")
    return vendor + "_" + model.split("/")[-1].replace("-", "_").replace(".", "_")


class PooledHTTPProvider(LLMProvider):
    def __init__(self, *, reuse_connections=True):
        self._http: aiohttp.ClientSession | None = None
        self._reuse_connections = reuse_connections

    @asynccontextmanager
    async def http_session(self):
        if not self._reuse_connections:
            async with aiohttp.ClientSession() as session:
                yield session
            return
        # No await between check and assignment: concurrent turns share one
        # pool. Cancellation closes the response, not other users' requests.
        if self._http is None or self._http.closed:
            self._http = aiohttp.ClientSession(
                connector=aiohttp.TCPConnector(ttl_dns_cache=300, keepalive_timeout=60)
            )
        yield self._http

    async def close(self):
        if self._http is not None:
            await self._http.close()
