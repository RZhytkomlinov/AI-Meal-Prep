"""Serve an MCP server from a coroutine the caller controls.

``FastMCP.run()`` owns the event loop, which leaves no place to open a client
before the server starts and close it after. Async SDK clients are bound to the
loop they were created on, so they must be built inside the loop that serves
requests. ``serve`` runs the server on the caller's loop instead::

    async def main() -> None:
        external = await ExternalServices.create(settings, only={"cosmos"})
        try:
            await serve(create_server(settings, PantryStore(...)))
        finally:
            await external.aclose()

    asyncio.run(main())

(``FastMCP(lifespan=...)`` is not an alternative: with ``stateless_http=True``
the SDK runs it once per request.)
"""

from __future__ import annotations

import uvicorn
from mcp.server.fastmcp import FastMCP


async def serve(server: FastMCP) -> None:
    """Equivalent to ``server.run(transport="streamable-http")``, on this loop."""
    config = uvicorn.Config(
        server.streamable_http_app(),
        host=server.settings.host,
        port=server.settings.port,
        log_level=server.settings.log_level.lower(),
    )
    await uvicorn.Server(config).serve()
