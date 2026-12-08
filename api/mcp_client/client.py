"""
MCP client for the tool servers this API consumes.

The first version filtered one combined tool list by name prefix
(``t.name.startswith("pantry")``), but the tools are called
``check_stock``/``get_price``/``nutrition_lookup`` - no name starts with a
server name, so the filter always matched nothing and the
``or all_tools`` fallback silently handed every tool to every node. Tools are
now requested per server, which is what the adapter supports.
"""

from __future__ import annotations

from functools import lru_cache

from langchain_core.tools import BaseTool
from langchain_mcp_adapters.client import MultiServerMCPClient

from config.logger import logger
from config.settings import get_settings


@lru_cache(maxsize=1)
def get_client() -> MultiServerMCPClient:
    settings = get_settings()
    # The user id must never come from the model, so identity travels as a
    # header on the MCP transport instead of a tool argument.
    headers = (
        {"X-Internal-Token": settings.mcp.internal_token} if settings.mcp.internal_token else {}
    )
    servers = {
        "nutrition": {
            "url": settings.mcp.nutrition_url,
            "transport": "streamable_http",
            "headers": headers,
        },
        "pantry": {
            "url": settings.mcp.pantry_url,
            "transport": "streamable_http",
            "headers": headers,
        },
        "grocery": {
            "url": settings.mcp.grocery_url,
            "transport": "streamable_http",
            "headers": headers,
        },
    }
    return MultiServerMCPClient(servers)


async def get_mcp_tools(server_names: list[str]) -> list[BaseTool]:
    """Collect tools from the named servers only.

    A server that is down yields no tools and logs; one unavailable price
    lookup should not take down a whole plan generation.
    """
    client = get_client()
    tools: list[BaseTool] = []
    for name in server_names:
        try:
            tools.extend(await client.get_tools(server_name=name))
        except Exception:
            logger.exception("MCP server %r unavailable; continuing without its tools", name)
    return tools
