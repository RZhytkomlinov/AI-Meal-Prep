"""
Standalone MCP server for pantry inventory. Run separately:
`python -m mcp_servers.pantry_server.main` (port 8002).
Talks to the same Cosmos DB "pantry" container the main API writes to -
this server is the single source of truth for pantry reads/writes, whether
the caller is this app's own agent or another MCP client entirely.
"""

from azure.cosmos import CosmosClient
from mcp.server.fastmcp import FastMCP

mcp = FastMCP("pantry-server", stateless_http=True)

_client = CosmosClient("REPLACE_WITH_COSMOS_ENDPOINT", credential="REPLACE_WITH_COSMOS_KEY")
_container = _client.get_database_client("mealplanner").get_container_client("pantry")


@mcp.tool()
async def check_stock(user_id: str, item: str) -> bool:
    """Check whether an ingredient is already in the user's pantry."""
    try:
        doc = _container.read_item(item="current", partition_key=user_id)
    except Exception:
        return False
    items = [i["name"].lower() for i in doc.get("items", [])]
    return item.lower() in items


@mcp.tool()
async def add_item(user_id: str, item: str, quantity: str = "") -> dict:
    """Add an item to the user's pantry (e.g. after a grocery run)."""
    try:
        doc = _container.read_item(item="current", partition_key=user_id)
    except Exception:
        doc = {"id": "current", "user_id": user_id, "items": []}
    doc["items"].append({"name": item, "quantity": quantity})
    _container.upsert_item(doc)
    return {"status": "added", "item": item}


@mcp.tool()
async def deduct_used(user_id: str, item: str) -> dict:
    """Remove an item from the pantry once it's been used in a meal."""
    try:
        doc = _container.read_item(item="current", partition_key=user_id)
    except Exception:
        return {"status": "not_found"}
    doc["items"] = [i for i in doc.get("items", []) if i["name"].lower() != item.lower()]
    _container.upsert_item(doc)
    return {"status": "removed", "item": item}


if __name__ == "__main__":
    mcp.run(transport="streamable-http")
