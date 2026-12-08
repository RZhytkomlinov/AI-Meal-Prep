"""
Standalone MCP server for grocery price lookups. Run separately:
`python -m mcp_servers.grocery_server.main` (port 8003).
Prices are mocked here - swap _PRICE_TABLE for a real store API/scrape
when you want this to be more than a demo.
"""

import random

from mcp.server.fastmcp import FastMCP

mcp = FastMCP("grocery-server", stateless_http=True)

_PRICE_TABLE = {
    "chicken breast": 4.50,
    "rice": 1.20,
    "broccoli": 2.10,
    "eggs": 3.00,
    "spinach": 2.50,
}


@mcp.tool()
async def get_price(item: str, store: str = "default") -> float:
    """Get the estimated price for a grocery item at a given store."""
    base = _PRICE_TABLE.get(item.lower())
    if base is None:
        # Mock pricing for items not in the table; not security-sensitive.
        base = round(random.uniform(1.5, 6.0), 2)  # noqa: S311
    return base


if __name__ == "__main__":
    mcp.run(transport="streamable-http")
