"""
Pantry inventory as an MCP server.

Run separately: ``python -m mcp_servers.pantry_server.main`` (port 8002).
Reads and writes the same Cosmos ``pantry`` container the API uses, so this
server is the single source of truth whether the caller is this app's agent or
another MCP client.

Changes from the first version:
* The Cosmos endpoint and credential were hardcoded placeholders, so the
  server could not start without editing the source. They come from settings
  now, keyless by default.
* The client was built at import time, which meant importing the module
  opened a connection. It is built lazily and reused.
* The synchronous Cosmos client was called from ``async def`` tools, blocking
  the event loop on every call. These are the ``.aio`` clients.

Still outstanding (next phase): ``user_id`` is a tool argument, so the model
chooses whose pantry to read. Identity has to come from the transport header
(``X-Internal-Token`` plus a user header), not from the model. Until then this
server must not be exposed outside the API's own network.
"""

from __future__ import annotations

from functools import lru_cache

from azure.cosmos.aio import ContainerProxy, CosmosClient
from mcp.server.fastmcp import FastMCP

from config.logger import get_logger
from config.settings import get_settings

logger = get_logger("mcp.pantry")

mcp = FastMCP("pantry-server", stateless_http=True)


@lru_cache(maxsize=1)
def _container() -> ContainerProxy:
    settings = get_settings()
    if not settings.cosmos.endpoint:
        raise RuntimeError("COSMOS_ENDPOINT is not set")

    if settings.cosmos.uses_key:
        logger.warning("Cosmos: key auth (prefer RBAC with Managed Identity)")
        client = CosmosClient(settings.cosmos.endpoint, credential=settings.cosmos.key)
    else:
        from azure.identity.aio import DefaultAzureCredential

        client = CosmosClient(settings.cosmos.endpoint, credential=DefaultAzureCredential())

    return client.get_database_client(settings.cosmos.database).get_container_client("pantry")


async def _read_pantry(user_id: str) -> dict:
    from azure.cosmos.exceptions import CosmosResourceNotFoundError

    try:
        return await _container().read_item(item="current", partition_key=user_id)
    except CosmosResourceNotFoundError:
        return {"id": "current", "user_id": user_id, "items": []}


@mcp.tool()
async def check_stock(user_id: str, item: str) -> bool:
    """Check whether an ingredient is already in the user's pantry."""
    try:
        document = await _read_pantry(user_id)
    except Exception:
        logger.exception("Pantry read failed for user %s", user_id)
        # Reporting "not in stock" is the safe default: the worst outcome is
        # buying something twice, rather than planning around an ingredient
        # that is not there.
        return False

    names = {str(entry.get("name", "")).lower() for entry in document.get("items", [])}
    return item.strip().lower() in names


@mcp.tool()
async def add_item(user_id: str, item: str, quantity: str = "") -> dict:
    """Add an item to the user's pantry (e.g. after a grocery run)."""
    try:
        document = await _read_pantry(user_id)
        name = item.strip()
        # Idempotent: adding the same item twice updates its quantity rather
        # than duplicating the row, since a retried tool call is normal.
        for entry in document.get("items", []):
            if str(entry.get("name", "")).lower() == name.lower():
                entry["quantity"] = quantity
                break
        else:
            document.setdefault("items", []).append({"name": name, "quantity": quantity})

        await _container().upsert_item(document)
    except Exception:
        logger.exception("Pantry add failed for user %s", user_id)
        return {"status": "error", "item": item}

    return {"status": "added", "item": item}


@mcp.tool()
async def deduct_used(user_id: str, item: str) -> dict:
    """Remove an item from the pantry once it has been used in a meal."""
    try:
        document = await _read_pantry(user_id)
        before = len(document.get("items", []))
        document["items"] = [
            entry
            for entry in document.get("items", [])
            if str(entry.get("name", "")).lower() != item.strip().lower()
        ]
        if len(document["items"]) == before:
            return {"status": "not_found", "item": item}

        await _container().upsert_item(document)
    except Exception:
        logger.exception("Pantry deduct failed for user %s", user_id)
        return {"status": "error", "item": item}

    return {"status": "removed", "item": item}


@mcp.tool()
async def list_pantry(user_id: str) -> dict:
    """List everything currently in the user's pantry."""
    try:
        document = await _read_pantry(user_id)
    except Exception:
        logger.exception("Pantry list failed for user %s", user_id)
        return {"items": [], "error": "pantry unavailable"}

    return {"items": document.get("items", [])}


if __name__ == "__main__":
    mcp.run(transport="streamable-http")
