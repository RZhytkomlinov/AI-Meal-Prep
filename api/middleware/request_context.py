"""
Give every request an id, and put it where the logger can find it.

Written as raw ASGI rather than ``BaseHTTPMiddleware`` on purpose. That class
runs the handler in a separate anyio task group, and ``ContextVar`` values set
inside it are not visible to the endpoint - which would defeat the whole point.
It also breaks streaming responses, and ``/agent/stream`` is one.

The id is taken from the incoming header when there is one, so a trace that
starts at the front door keeps the same id through the API, and generated
otherwise. It goes back out on the response, so a user reporting "it failed"
can quote the one string that finds every line for their request.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any

from config.correlation import (
    new_request_id,
    reset_request_context,
    set_request_context,
)

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]

REQUEST_ID_HEADER = b"x-request-id"


class RequestContextMiddleware:
    def __init__(self, app: Callable[[Scope, Receive, Send], Awaitable[None]]) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            # Lifespan and websocket scopes have no request to identify.
            await self.app(scope, receive, send)
            return

        incoming = dict(scope.get("headers") or {})
        request_id = (incoming.get(REQUEST_ID_HEADER) or b"").decode("latin-1").strip()
        request_id = request_id[:128] or new_request_id()

        async def send_with_request_id(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers") or [])
                headers.append((REQUEST_ID_HEADER, request_id.encode("latin-1")))
                message = {**message, "headers": headers}
            await send(message)

        tokens = set_request_context(request_id=request_id)
        try:
            await self.app(scope, receive, send_with_request_id)
        finally:
            # A task from a pool must not inherit the previous request's id.
            reset_request_context(tokens)
