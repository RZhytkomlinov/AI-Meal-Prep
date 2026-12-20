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

from observability.request_metadata import (
    new_request_id,
    reset_request_metadata,
    set_request_metadata,
)

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]

REQUEST_ID_HEADER = b"x-request-id"


class RequestMetadataMiddleware:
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
                # Only if nobody set it already: the error handlers set it
                # themselves, because their response does not pass through
                # this wrapper, and appending a second copy would make the
                # header read "<id>, <id>".
                if not any(name.lower() == REQUEST_ID_HEADER for name, _ in headers):
                    headers.append((REQUEST_ID_HEADER, request_id.encode("latin-1")))
                    message = {**message, "headers": headers}
            await send(message)

        # Also in the scope, not only the ContextVar, because Starlette's
        # ServerErrorMiddleware sits *outside* this middleware: when an
        # unhandled exception reaches its handler, this one's `finally` has
        # already unbound the context. The scope is the same object there, so
        # a 500 can still name its request - which is the case where an id
        # matters most.
        scope.setdefault("state", {})["request_id"] = request_id

        tokens = set_request_metadata(request_id=request_id)
        try:
            await self.app(scope, receive, send_with_request_id)
        finally:
            # A task from a pool must not inherit the previous request's id.
            reset_request_metadata(tokens)
