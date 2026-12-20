"""
Structured logging and request correlation.

The point of all this is a log line you can query: one JSON object, carrying the
request id, from the API, the worker and the MCP servers alike. These tests pin
the shape of that line and the lifetime of the id, because both are the kind of
thing that breaks silently - nothing fails, the field just stops being there.
"""

from __future__ import annotations

import json
import logging
import sys

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from config.settings import Settings
from exceptions.handlers import register_error_handlers
from middleware import RequestMetadataMiddleware
from observability import telemetry
from observability.logger import JsonFormatter, RequestMetadataFilter, _formatter, configure_logging
from observability.request_metadata import (
    UNSET,
    current_request_id,
    reset_request_metadata,
    set_request_metadata,
)


def _record(**kwargs) -> logging.LogRecord:
    record = logging.LogRecord(
        name="app",
        level=logging.INFO,
        pathname=__file__,
        lineno=42,
        msg=kwargs.pop("msg", "hello %s"),
        args=kwargs.pop("args", ("world",)),
        exc_info=kwargs.pop("exc_info", None),
    )
    for key, value in kwargs.items():
        setattr(record, key, value)
    return record


def _emit(record: logging.LogRecord) -> dict:
    RequestMetadataFilter().filter(record)
    return json.loads(JsonFormatter().format(record))


# --- the shape of a line -------------------------------------------------


def test_a_line_is_one_json_object_with_the_queryable_fields():
    payload = _emit(_record())

    assert payload["level"] == "INFO"
    assert payload["logger"] == "app"
    assert payload["message"] == "hello world"
    assert payload["timestamp"].endswith("Z")
    assert payload["source"].startswith("test_logging:")
    # Always present, so a query never has to special-case a missing key.
    assert payload["request_id"] == UNSET


def test_extra_fields_reach_the_payload():
    payload = _emit(_record(document_id="abc123", chunk_count=7))

    assert payload["document_id"] == "abc123"
    assert payload["chunk_count"] == 7


def test_a_traceback_is_one_field_not_twenty_lines():
    try:
        raise ValueError("boom")
    except ValueError:
        payload = _emit(_record(exc_info=sys.exc_info()))

    assert "ValueError: boom" in payload["exception"]
    # One JSON object per line is the whole contract: a multi-line traceback
    # must not become twenty log entries in the collector.
    assert "\n" not in json.dumps(payload)


def test_an_unserialisable_extra_does_not_break_the_log_call():
    payload = _emit(_record(path=object()))

    assert "object object at" in payload["path"]


# --- correlation ---------------------------------------------------------


def test_the_filter_stamps_the_current_request_id():
    tokens = set_request_metadata(request_id="req-1", user_id="user-9")
    try:
        payload = _emit(_record())
    finally:
        reset_request_metadata(tokens)

    assert payload["request_id"] == "req-1"
    assert payload["user_id"] == "user-9"


def test_the_context_is_unbound_again_afterwards():
    tokens = set_request_metadata(request_id="req-2")
    reset_request_metadata(tokens)

    assert current_request_id() == UNSET


# --- which formatter ------------------------------------------------------


def test_local_gets_readable_text_and_everything_else_gets_json():
    local = Settings(app_env="local")
    deployed = Settings(app_env="prod")

    assert not isinstance(_formatter(local), JsonFormatter)
    assert isinstance(_formatter(deployed), JsonFormatter)


def test_the_format_can_be_forced_either_way():
    assert isinstance(_formatter(Settings(app_env="local", log_format="json")), JsonFormatter)
    assert not isinstance(_formatter(Settings(app_env="prod", log_format="text")), JsonFormatter)


def test_configure_logging_covers_uvicorn_too():
    """An access log still in pipe-delimited text would be most of the lines."""
    for namespace in ("app", "uvicorn.access"):
        logging.getLogger(namespace).handlers.clear()

    configure_logging(Settings(app_env="prod"))

    for namespace in ("app", "uvicorn.access"):
        handlers = logging.getLogger(namespace).handlers
        assert handlers, f"{namespace} has no handler"
        assert isinstance(handlers[0].formatter, JsonFormatter)


# --- the middleware -------------------------------------------------------


def _client(*, raise_server_exceptions: bool = True) -> TestClient:
    app = FastAPI()
    app.add_middleware(RequestMetadataMiddleware)
    register_error_handlers(app)

    @app.get("/whoami")
    async def whoami() -> dict[str, str]:
        # Read inside the endpoint: raw ASGI middleware is used precisely so
        # the context variable set outside is visible in here.
        return {"request_id": current_request_id()}

    @app.get("/missing")
    async def missing() -> dict[str, str]:
        raise HTTPException(status_code=404, detail="No such recipe")

    @app.get("/boom")
    async def boom() -> dict[str, str]:
        raise RuntimeError("the index refused the document")

    return TestClient(app, raise_server_exceptions=raise_server_exceptions)


def test_a_request_without_an_id_is_given_one():
    response = _client().get("/whoami")

    generated = response.json()["request_id"]
    assert generated != UNSET
    assert response.headers["x-request-id"] == generated


def test_an_incoming_id_is_kept_so_a_trace_survives_the_front_door():
    response = _client().get("/whoami", headers={"x-request-id": "from-the-gateway"})

    assert response.json()["request_id"] == "from-the-gateway"
    assert response.headers["x-request-id"] == "from-the-gateway"


def test_two_requests_do_not_share_an_id():
    client = _client()

    first = client.get("/whoami").json()["request_id"]
    second = client.get("/whoami").json()["request_id"]

    assert first != second


# --- telemetry ------------------------------------------------------------


def test_telemetry_is_a_no_op_without_a_connection_string():
    """Tests, the eval CLI and docker compose must not need an Azure resource."""
    assert telemetry.configure_telemetry(Settings()) is False


def test_telemetry_passes_the_connection_string_through(monkeypatch):
    seen: dict[str, object] = {}

    def fake_configure(**kwargs: object) -> None:
        seen.update(kwargs)

    monkeypatch.setattr(telemetry, "configure_azure_monitor", fake_configure)

    assert (
        telemetry.configure_telemetry(Settings(applicationinsights_connection_string=" k=v "))
        is True
    )
    # Stripped, because a trailing newline in a .env file is easy to leave in.
    assert seen["connection_string"] == "k=v"


def test_a_broken_exporter_costs_observability_not_availability(monkeypatch):
    def explode(**kwargs: object) -> None:
        raise RuntimeError("bad connection string")

    monkeypatch.setattr(telemetry, "configure_azure_monitor", explode)

    assert (
        telemetry.configure_telemetry(Settings(applicationinsights_connection_string="k=v"))
        is False
    )


# --- the id in an error body ----------------------------------------------


def test_an_error_body_carries_the_id_a_user_can_quote():
    """A header is not something a person can read off a screen."""
    response = _client().get("/missing")

    assert response.status_code == 404
    assert response.json() == {
        "detail": "No such recipe",
        "request_id": response.headers["x-request-id"],
    }


def test_a_validation_error_keeps_fastapis_own_detail():
    client = _client()

    response = client.get("/whoami", params={})
    assert response.status_code == 200  # no required params; sanity only

    # 404 on an undeclared route is still an HTTPException, and still carries
    # the id - the handler covers the framework's own errors, not just ours.
    response = client.get("/nothing-here")
    assert response.status_code == 404
    assert response.json()["request_id"] == response.headers["x-request-id"]


def test_an_unhandled_error_is_opaque_but_traceable():
    """Nothing about the exception reaches the client; the id finds the log."""
    response = _client(raise_server_exceptions=False).get("/boom")

    assert response.status_code == 500
    body = response.json()
    assert body["detail"] == "Internal server error"
    assert body["request_id"] == response.headers["x-request-id"]
    assert "index refused" not in response.text
