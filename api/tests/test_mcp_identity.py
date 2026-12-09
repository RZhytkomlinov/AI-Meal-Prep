"""
The model must not be able to choose whose data a tool reads.

The pantry tools used to take ``user_id`` as a parameter, so a prompt
injection in an uploaded recipe - and recipe text does reach the model - could
have asked for another user's pantry. Identity now arrives in transport
headers that are set before the model runs.
"""

from __future__ import annotations

import inspect

import pytest

from mcp_client.client import TOKEN_HEADER, USER_HEADER, build_client, get_mcp_tools


def test_no_pantry_tool_accepts_a_user_id_argument():
    """The regression test for the access-control hole. If a user_id parameter
    ever reappears on one of these tools, the model can choose it again."""
    from mcp_servers.pantry_server import main as pantry

    for name in ("check_stock", "add_item", "deduct_used", "list_pantry"):
        tool = getattr(pantry, name)
        # FastMCP wraps the function; unwrap to the original where needed.
        function = getattr(tool, "fn", None) or getattr(tool, "__wrapped__", tool)
        parameters = set(inspect.signature(function).parameters)
        assert "user_id" not in parameters, f"{name} still takes user_id from the model"


def test_identity_is_sent_as_a_header(settings, monkeypatch):
    monkeypatch.setattr(settings.mcp, "internal_token", "test-token")
    monkeypatch.setattr("mcp_client.client.get_settings", lambda: settings)

    client = build_client("42")
    connections = getattr(client, "connections", None) or getattr(client, "_connections", {})
    headers = next(iter(connections.values()))["headers"]

    assert headers[USER_HEADER] == "42"
    assert headers[TOKEN_HEADER] == "test-token"


def test_the_token_header_is_omitted_when_unconfigured(settings, monkeypatch):
    monkeypatch.setattr(settings.mcp, "internal_token", "")
    monkeypatch.setattr("mcp_client.client.get_settings", lambda: settings)

    client = build_client("42")
    connections = getattr(client, "connections", None) or getattr(client, "_connections", {})
    headers = next(iter(connections.values()))["headers"]

    assert USER_HEADER in headers
    assert TOKEN_HEADER not in headers


def test_every_configured_server_gets_the_headers(settings, monkeypatch):
    monkeypatch.setattr("mcp_client.client.get_settings", lambda: settings)
    client = build_client("7")
    connections = getattr(client, "connections", None) or getattr(client, "_connections", {})

    assert set(connections) == {"nutrition", "pantry", "grocery"}
    for connection in connections.values():
        assert connection["headers"][USER_HEADER] == "7"


async def test_an_unknown_server_name_is_a_programming_error(settings, monkeypatch):
    monkeypatch.setattr("mcp_client.client.get_settings", lambda: settings)
    with pytest.raises(ValueError, match="Unknown MCP server"):
        await get_mcp_tools(["pantyr"], user_id="1")


async def test_an_unavailable_server_yields_no_tools_rather_than_failing(settings, monkeypatch):
    """One broken price lookup must not fail a whole plan."""
    monkeypatch.setattr("mcp_client.client.get_settings", lambda: settings)

    class DeadClient:
        async def get_tools(self, server_name: str):
            raise ConnectionError("refused")

    monkeypatch.setattr("mcp_client.client.build_client", lambda _user_id: DeadClient())

    assert await get_mcp_tools(["grocery"], user_id="1") == []


# --- server-side identity checks -------------------------------------------


class _FakeRequest:
    def __init__(self, headers: dict[str, str]) -> None:
        self.headers = headers


class _FakeContext:
    def __init__(self, headers: dict[str, str] | None) -> None:
        class _RequestContext:
            request = _FakeRequest(headers) if headers is not None else None

        self.request_context = _RequestContext()


def test_server_reads_the_user_from_the_header(settings, monkeypatch):
    from mcp_servers.pantry_server import main as pantry

    monkeypatch.setattr(settings.mcp, "internal_token", "")
    monkeypatch.setattr(pantry, "get_settings", lambda: settings)

    context = _FakeContext({"x-user-id": "99"})
    assert pantry._caller_user_id(context) == "99"


def test_server_refuses_a_call_with_no_identity(settings, monkeypatch):
    from mcp_servers.pantry_server import main as pantry

    monkeypatch.setattr(settings.mcp, "internal_token", "")
    monkeypatch.setattr(pantry, "get_settings", lambda: settings)

    with pytest.raises(pantry.NotAuthorised):
        pantry._caller_user_id(_FakeContext({}))


def test_server_refuses_a_bad_internal_token(settings, monkeypatch):
    from mcp_servers.pantry_server import main as pantry

    monkeypatch.setattr(settings.mcp, "internal_token", "correct-token")
    monkeypatch.setattr(pantry, "get_settings", lambda: settings)

    with pytest.raises(pantry.NotAuthorised, match="internal token"):
        pantry._caller_user_id(_FakeContext({"x-user-id": "1", "x-internal-token": "wrong"}))


def test_server_accepts_a_matching_internal_token(settings, monkeypatch):
    from mcp_servers.pantry_server import main as pantry

    monkeypatch.setattr(settings.mcp, "internal_token", "correct-token")
    monkeypatch.setattr(pantry, "get_settings", lambda: settings)

    context = _FakeContext({"x-user-id": "5", "x-internal-token": "correct-token"})
    assert pantry._caller_user_id(context) == "5"


def test_header_lookup_is_case_insensitive(settings, monkeypatch):
    from mcp_servers.pantry_server import main as pantry

    monkeypatch.setattr(settings.mcp, "internal_token", "")
    monkeypatch.setattr(pantry, "get_settings", lambda: settings)

    assert pantry._caller_user_id(_FakeContext({"X-User-Id": "3"})) == "3"


def test_no_http_request_means_no_identity(settings, monkeypatch):
    """Over stdio there are no headers, so there is no identity - and the
    server refuses rather than guessing."""
    from mcp_servers.pantry_server import main as pantry

    monkeypatch.setattr(settings.mcp, "internal_token", "")
    monkeypatch.setattr(pantry, "get_settings", lambda: settings)

    with pytest.raises(pantry.NotAuthorised):
        pantry._caller_user_id(_FakeContext(None))
