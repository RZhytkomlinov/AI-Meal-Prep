"""Shared MCP clients are injected and live as long as the caller keeps them."""

from __future__ import annotations

import httpx


async def test_nutrition_tool_uses_the_injected_client(settings):
    from mcp_servers.nutrition_server.main import create_server

    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.params["query"])
        return httpx.Response(200, json={"foods": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        server = create_server(settings, client)
        await server.call_tool("nutrition_lookup", {"food_name": "kale"})
        # The client is still usable after the first call: nothing in the
        # server closes it, because the caller owns it.
        await server.call_tool("nutrition_lookup", {"food_name": "rice"})

    assert seen == ["kale", "rice"]


async def test_pantry_store_reads_from_the_injected_container():
    from mcp_servers.pantry_server.main import PantryStore

    class FakeContainer:
        async def read_item(self, item, partition_key):
            return {"id": item, "user_id": partition_key, "items": [{"name": "rice"}]}

    document = await PantryStore(FakeContainer()).read("7")
    assert document["items"] == [{"name": "rice"}]
