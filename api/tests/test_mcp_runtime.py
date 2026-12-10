"""Shared MCP resources must live for the process, not for one request."""

from __future__ import annotations

from contextlib import asynccontextmanager

import httpx
from starlette.testclient import TestClient

from mcp_servers.grocery_server.main import create_server
from mcp_servers.runtime import build_app


def test_scope_opens_once_and_closes_on_shutdown():
    events: list[str] = []

    @asynccontextmanager
    async def scope():
        events.append("open")
        try:
            yield
        finally:
            events.append("close")

    app = build_app(create_server(), scope())
    with TestClient(app) as client:
        # Several stateless requests must not re-enter the scope.
        for _ in range(3):
            client.post("/mcp", json={}, headers={"accept": "application/json"})
        assert events == ["open"]
    assert events == ["open", "close"]


async def test_nutrition_tool_uses_the_injected_client(settings):
    from mcp_servers.nutrition_server.main import create_server as create_nutrition

    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.params["query"])
        return httpx.Response(200, json={"foods": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        server = create_nutrition(settings, client)
        result = await server.call_tool("nutrition_lookup", {"food_name": "kale"})
        # Called twice: the client is still open after the first call.
        await server.call_tool("nutrition_lookup", {"food_name": "rice"})

    assert seen == ["kale", "rice"]
    assert result is not None
