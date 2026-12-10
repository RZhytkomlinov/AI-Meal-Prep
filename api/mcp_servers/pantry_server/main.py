"""
Pantry inventory as an MCP server.

Run separately: ``python -m mcp_servers.pantry_server.main`` (port 8002).
Reads and writes the same Cosmos ``pantry`` container the API uses, so this
server is the single source of truth whether the caller is this app's agent or
another MCP client.

Identity comes from the transport, not from the model
-----------------------------------------------------
Every tool here used to take ``user_id`` as a parameter, which means the
*model* chose whose pantry to read and write. A prompt injection in an
uploaded recipe - and recipe text does reach the model - could have asked it
for another user's pantry, and the server would have complied. That is an
access-control hole dressed up as a function signature.

The user id now arrives as the ``X-User-Id`` header, set by the API when it
builds its MCP client, and ``X-Internal-Token`` shows the call came from the
API. Neither is a tool argument, so there is nothing for the model to choose.

``stateless_http=True`` is required for this to be safe: on a stateful
streamable-HTTP session, a tool call can observe the request context of the
*first* request in the session rather than the current one, which would hand a
tool the wrong user's identity.

This is still not a public-facing authorisation model - the token is a shared
secret, not a per-user credential - so the server belongs on the API's own
network, never on the open internet.
"""

from __future__ import annotations

import hmac
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from azure.cosmos.aio import ContainerProxy
from mcp.server.fastmcp import Context, FastMCP

from config.clients import AzureClients
from config.logger import configure_logging, get_logger
from config.settings import Settings

logger = get_logger("mcp.pantry")

USER_HEADER = "x-user-id"
# A header *name*, not a secret. The expected value comes from settings.
TOKEN_HEADER = "x-internal-token"  # noqa: S105


class NotAuthorised(PermissionError):
    """No usable identity on the request."""


def _headers(ctx: Context | None) -> dict[str, str]:
    """Headers from the current HTTP request, lower-cased.

    Returns an empty dict when there is no HTTP request - over stdio, for
    instance - rather than raising, so the caller decides what that means.
    """
    try:
        request = ctx.request_context.request  # type: ignore[union-attr]
        if request is None:
            return {}
        return {key.lower(): value for key, value in request.headers.items()}
    except Exception:
        return {}


def _caller_user_id(ctx: Context | None, settings: Settings) -> str:
    """The authenticated user for this call. Raises if absent or unverified."""
    headers = _headers(ctx)

    expected = settings.mcp.internal_token
    if expected:
        presented = headers.get(TOKEN_HEADER, "")
        # Constant-time comparison: a shared secret checked with == leaks its
        # prefix through timing.
        if not hmac.compare_digest(presented, expected):
            raise NotAuthorised("Missing or invalid internal token")
    # No token configured: the client already logs a warning about it. The
    # server still refuses to act without an identity.

    user_id = headers.get(USER_HEADER, "").strip()
    if not user_id:
        raise NotAuthorised(
            "No X-User-Id header. This server takes its identity from the "
            "transport, not from a tool argument."
        )
    return user_id


class PantryStore:
    """Pantry documents in one Cosmos container."""

    def __init__(self, container: ContainerProxy | None = None) -> None:
        self._container = container

    @property
    def container(self) -> ContainerProxy:
        if self._container is None:
            raise RuntimeError("Cosmos DB is not configured (set COSMOS_ENDPOINT)")
        return self._container

    async def read(self, user_id: str) -> dict[str, Any]:
        from azure.cosmos.exceptions import CosmosResourceNotFoundError

        try:
            return await self.container.read_item(item="current", partition_key=user_id)
        except CosmosResourceNotFoundError:
            return {"id": "current", "user_id": user_id, "items": []}

    def attach(self, container: ContainerProxy) -> None:
        self._container = container

    async def save(self, document: dict[str, Any]) -> None:
        await self.container.upsert_item(document)


def create_server(settings: Settings, store: PantryStore | None = None) -> FastMCP:
    """Build the pantry tool server from explicit settings.

    Tools are closures over ``settings`` and ``store`` rather than readers of a
    global, which keeps them testable and keeps the model-facing signatures
    free of anything but the tool's own arguments.
    """
    pantry = store or PantryStore()
    mcp = FastMCP("pantry-server", stateless_http=True)

    @mcp.tool()
    async def check_stock(item: str, ctx: Context) -> bool:
        """Check whether an ingredient is already in the signed-in user's pantry."""
        try:
            user_id = _caller_user_id(ctx, settings)
        except NotAuthorised as exc:
            logger.warning("check_stock refused: %s", exc)
            return False

        try:
            document = await pantry.read(user_id)
        except Exception:
            logger.exception("Pantry read failed for user %s", user_id)
            # "Not in stock" is the safe default: the worst outcome is buying
            # something twice, rather than planning around an ingredient that
            # is not actually there.
            return False

        names = {str(entry.get("name", "")).lower() for entry in document.get("items", [])}
        return item.strip().lower() in names

    @mcp.tool()
    async def add_item(item: str, ctx: Context, quantity: str = "") -> dict:
        """Add an item to the signed-in user's pantry (e.g. after a grocery run)."""
        try:
            user_id = _caller_user_id(ctx, settings)
        except NotAuthorised as exc:
            return {"status": "unauthorised", "detail": str(exc)}

        try:
            document = await pantry.read(user_id)
            name = item.strip()
            # Idempotent: a retried tool call is normal, and this used to
            # duplicate the row.
            for entry in document.get("items", []):
                if str(entry.get("name", "")).lower() == name.lower():
                    entry["quantity"] = quantity
                    break
            else:
                document.setdefault("items", []).append({"name": name, "quantity": quantity})

            await pantry.save(document)
        except Exception:
            logger.exception("Pantry add failed for user %s", user_id)
            return {"status": "error", "item": item}

        return {"status": "added", "item": item}

    @mcp.tool()
    async def deduct_used(item: str, ctx: Context) -> dict:
        """Remove an item from the pantry once it has been used in a meal."""
        try:
            user_id = _caller_user_id(ctx, settings)
        except NotAuthorised as exc:
            return {"status": "unauthorised", "detail": str(exc)}

        try:
            document = await pantry.read(user_id)
            before = len(document.get("items", []))
            document["items"] = [
                entry
                for entry in document.get("items", [])
                if str(entry.get("name", "")).lower() != item.strip().lower()
            ]
            if len(document["items"]) == before:
                return {"status": "not_found", "item": item}

            await pantry.save(document)
        except Exception:
            logger.exception("Pantry deduct failed for user %s", user_id)
            return {"status": "error", "item": item}

        return {"status": "removed", "item": item}

    @mcp.tool()
    async def list_pantry(ctx: Context) -> dict:
        """List everything currently in the signed-in user's pantry."""
        try:
            user_id = _caller_user_id(ctx, settings)
        except NotAuthorised as exc:
            return {"items": [], "error": str(exc)}

        try:
            document = await pantry.read(user_id)
        except Exception:
            logger.exception("Pantry list failed for user %s", user_id)
            return {"items": [], "error": "pantry unavailable"}

        return {"items": document.get("items", [])}

    return mcp


@asynccontextmanager
async def pantry_scope(settings: Settings, store: PantryStore) -> AsyncIterator[None]:
    """Open the Cosmos client for the life of the process and close it after.

    Uses the same factory as the API, so there is one way to authenticate and
    one place that closes it.
    """
    clients = await AzureClients.create(settings)
    try:
        if clients.cosmos_db is not None:
            store.attach(clients.cosmos_db.get_container_client("pantry"))
        else:
            logger.warning("COSMOS_ENDPOINT is not set; pantry calls will report an error")
        yield
    finally:
        await clients.aclose()


if __name__ == "__main__":
    from config.settings import get_settings
    from mcp_servers.runtime import serve

    # Composition root: this process resolves its settings exactly once.
    settings = get_settings()
    configure_logging(settings)
    pantry_store = PantryStore()
    serve(create_server(settings, pantry_store), pantry_scope(settings, pantry_store))
