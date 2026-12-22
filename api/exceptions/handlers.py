"""
Error responses that carry the request id.

The id goes on every response as `x-request-id`, which is the right place for
it: a 204 has no body, a streaming response has no single body, and the shape
of a 422 is FastAPI's rather than ours. But a header is not what a person can
read off a screen, and "something went wrong" with nothing to quote is the
most useless error message there is - so error *bodies* carry it too. One
string, in the UI and in every log line for that request.

The catch-all also exists to make sure an unhandled exception is logged at all.
Without it the traceback goes to Starlette's own logger, outside the app's
namespaces, so it would be formatted as text while everything else is JSON.
"""

from __future__ import annotations

from typing import cast

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from observability.logger import get_logger
from observability.request_metadata import UNSET, current_request_id

logger = get_logger()


def _request_id(request: Request) -> str:
    """The scope first, the context second.

    An unhandled exception is handled by ServerErrorMiddleware, which wraps
    this app *outside* RequestMetadataMiddleware - so by then the context
    variable has been unbound and only the scope still knows the id.
    """
    from_scope = getattr(request.state, "request_id", None)
    return str(from_scope) if from_scope else current_request_id()


def _body(request: Request, detail: object) -> dict[str, object]:
    payload: dict[str, object] = {"detail": detail}
    request_id = _request_id(request)
    if request_id != UNSET:
        payload["request_id"] = request_id
    return payload


def _headers(request: Request) -> dict[str, str]:
    """ServerErrorMiddleware's response bypasses the middleware's own send
    wrapper, so an error response sets the header itself."""
    request_id = _request_id(request)
    return {"x-request-id": request_id} if request_id != UNSET else {}


# Headers that describe the *body* of the response they came from, and
# therefore must not travel to a different body.
_BODY_HEADERS = frozenset({"content-length", "content-type"})


def _carried_headers(response: JSONResponse) -> dict[str, str]:
    """The exception's own headers, taken off the response FastAPI built, with
    the ones that describe its body left behind.

    This is the subtle part, and it was wrong for three weeks. An
    ``HTTPException`` can carry headers a client acts on - ``WWW-Authenticate``
    on a 401, ``Retry-After`` on a 429 - so they have to be copied over.
    ``Content-Length`` is not one of them: it belongs to FastAPI's
    ``{"detail": ...}``, while the body returned here adds ``request_id`` and is
    longer. Starlette's ``init_headers`` only computes a ``content-length`` when
    the caller supplied none, so handing it a stale one made it stick - and
    ``Content-Type`` likewise, which ``JSONResponse`` sets for itself.

    Nothing caught it because the ASGI test client does not enforce the header.
    A real server does: h11 refuses the extra bytes, so **every**
    ``HTTPException`` response went out declaring a length it did not send,
    with the body dropped. A 404 on the deployed API answered
    ``content-length: 22`` and nothing at all.
    """
    return {
        name: value for name, value in response.headers.items() if name.lower() not in _BODY_HEADERS
    }


async def handle_http_exception(request: Request, exc: Exception) -> JSONResponse:
    """An HTTPException, with the id added to the body FastAPI would return."""
    # Starlette types every handler as taking `Exception`; narrowing with a
    # cast keeps the signature it demands without an assert the linter bans.
    exc = cast(StarletteHTTPException, exc)
    if exc.status_code < 500:
        # 404s and 401s are routine and say everything in the status code;
        # logging each one at WARNING is noise, not signal.
        logger.debug("HTTP %s on %s", exc.status_code, request.url.path)
    else:
        logger.warning("HTTP %s on %s: %s", exc.status_code, request.url.path, exc.detail)

    response = await http_exception_handler(request, exc)
    if isinstance(response, JSONResponse) and exc.status_code >= 400:
        return JSONResponse(
            status_code=exc.status_code,
            content=_body(request, exc.detail),
            headers={**_carried_headers(response), **_headers(request)},
        )
    # 304 and 204 carry no body; returning one would be a protocol error.
    return response  # type: ignore[return-value]


async def handle_validation_error(request: Request, exc: Exception) -> JSONResponse:
    """A 422, with its errors kept exactly as FastAPI renders them."""
    exc = cast(RequestValidationError, exc)
    logger.info("Validation failed on %s: %d error(s)", request.url.path, len(exc.errors()))
    return JSONResponse(
        status_code=422,
        content=_body(request, jsonable_encoder(exc.errors())),
        headers=_headers(request),
    )


async def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
    """Anything unhandled: log the traceback, return the id, leak nothing."""
    logger.exception("Unhandled error on %s", request.url.path)
    return JSONResponse(
        status_code=500,
        # Deliberately opaque. The detail is in the log line the id finds;
        # an exception message can carry a connection string or a file path.
        content=_body(request, "Internal server error"),
        headers=_headers(request),
    )


def register_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(StarletteHTTPException, handle_http_exception)
    app.add_exception_handler(RequestValidationError, handle_validation_error)
    app.add_exception_handler(Exception, handle_unexpected_error)
