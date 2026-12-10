"""Run an MCP server with process-lifetime resources.

``FastMCP(lifespan=...)`` is the wrong place for shared clients: with
``stateless_http=True`` the SDK runs the server once per *request*, so a
lifespan there would open and close the client on every tool call. Instead the
resources are opened once around the whole HTTP application, here.
"""

from __future__ import annotations

from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Any

import uvicorn
from mcp.server.fastmcp import FastMCP
from starlette.applications import Starlette


def build_app(server: FastMCP, scope: AbstractAsyncContextManager[Any] | None = None) -> Starlette:
    """The server's streamable-HTTP app, with ``scope`` held open while it runs."""
    app = server.streamable_http_app()
    if scope is None:
        return app

    session_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(inner_app: Starlette):
        async with scope, session_lifespan(inner_app):
            yield

    app.router.lifespan_context = lifespan
    return app


def serve(server: FastMCP, scope: AbstractAsyncContextManager[Any] | None = None) -> None:
    """Equivalent to ``server.run(transport="streamable-http")``, plus ``scope``."""
    app = build_app(server, scope)
    uvicorn.run(app, host=server.settings.host, port=server.settings.port)
