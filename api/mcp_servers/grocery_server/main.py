"""
Standalone MCP server for grocery price lookups. Run separately:
`python -m mcp_servers.grocery_server.main` (port 8003).
Prices are mocked here - pass a different ``price_table`` (or replace the lookup
with a real store API) when you want this to be more than a demo.
"""

from __future__ import annotations

import random
from collections.abc import Mapping

from mcp.server.fastmcp import FastMCP

DEFAULT_PRICE_TABLE: Mapping[str, float] = {
    "chicken breast": 4.50,
    "rice": 1.20,
    "broccoli": 2.10,
    "eggs": 3.00,
    "spinach": 2.50,
}


def create_server(price_table: Mapping[str, float] | None = None) -> FastMCP:
    """Build the grocery tool server. The price table is injected, not global."""
    prices = DEFAULT_PRICE_TABLE if price_table is None else price_table
    mcp = FastMCP("grocery-server", stateless_http=True)

    @mcp.tool()
    async def get_price(item: str, store: str = "default") -> float:
        """Get the estimated price for a grocery item at a given store."""
        base = prices.get(item.lower())
        if base is None:
            # Mock pricing for items not in the table; not security-sensitive.
            base = round(random.uniform(1.5, 6.0), 2)  # noqa: S311
        return base

    return mcp


if __name__ == "__main__":
    import asyncio

    from mcp_servers.runtime import serve

    asyncio.run(serve(create_server()))
