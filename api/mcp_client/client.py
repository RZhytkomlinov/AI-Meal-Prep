"""
MCP client for the tool servers this API consumes.

Identity travels in transport headers, not tool arguments
---------------------------------------------------------
The pantry tools used to take ``user_id`` as a parameter, which means the
*model* decided whose pantry to read. A prompt injection in an uploaded recipe
could have asked it to read someone else's. The user id is now set as a header
on the MCP transport when the client is built, so it is fixed before the model
runs and there is no argument for it to choose.

That is why the client is built per run rather than once per process: the
headers differ per user. ``MultiServerMCPClient`` is cheap to construct - it
holds configuration, and connections are made per ``get_tools`` call.

The servers run ``stateless_http=True``, which matters: with a stateful
streamable-HTTP session, tool calls can observe the request context of the
*first* request in the session rather than the current one, which would hand
a tool the wrong user's identity.
"""

from __future__ import annotations

from langchain_core.tools import BaseTool
from langchain_mcp_adapters.client import MultiServerMCPClient

from config.settings import Settings
from observability.logger import logger

SERVER_NAMES = ("nutrition", "pantry", "grocery")

# Headers the servers read. X-Internal-Token proves the call came from this
# API; X-User-Id says who it is for.
USER_HEADER = "X-User-Id"
# A header *name*, not a secret. The token itself comes from settings.
TOKEN_HEADER = "X-Internal-Token"  # noqa: S105


def build_client(settings: Settings, user_id: str) -> MultiServerMCPClient:
    """One client scoped to one user."""
    headers = {USER_HEADER: str(user_id)}
    if settings.mcp.internal_token:
        headers[TOKEN_HEADER] = settings.mcp.internal_token
    else:
        logger.warning(
            "MCP_INTERNAL_TOKEN is not set; the tool servers cannot verify that "
            "calls came from this API. Set it, and do not expose the servers "
            "outside the API's network."
        )

    urls = {
        "nutrition": settings.mcp.nutrition_url,
        "pantry": settings.mcp.pantry_url,
        "grocery": settings.mcp.grocery_url,
    }
    return MultiServerMCPClient(
        {
            name: {"url": url, "transport": "streamable_http", "headers": headers}
            for name, url in urls.items()
        }
    )


async def get_mcp_tools(
    settings: Settings, server_names: list[str], *, user_id: str
) -> list[BaseTool]:
    """Collect tools from the named servers, bound to one user.

    The first version filtered a single combined list by name prefix
    (``t.name.startswith("pantry")``), but no tool is named after its server -
    they are ``check_stock``, ``get_price``, ``nutrition_lookup`` - so the
    filter always matched nothing and an ``or all_tools`` fallback quietly
    handed every tool to every node.

    A server that is unavailable contributes no tools and logs; one broken
    price lookup should not fail a whole plan.
    """
    client = build_client(settings, user_id)
    tools: list[BaseTool] = []

    for name in server_names:
        if name not in SERVER_NAMES:
            raise ValueError(f"Unknown MCP server {name!r}; expected one of {SERVER_NAMES}")
        # Indexed, not `getattr(..., "")`: a blank URL means "this server was
        # not deployed", while a *missing* setting means somebody added a name
        # to SERVER_NAMES and not to MCPSettings, which is a bug and must not
        # read as the same thing. AttributeError at the first call is the loud
        # answer that deserves.
        if not getattr(settings.mcp, f"{name}_url"):
            # Not deployed is not the same as down: there is nothing to connect
            # to, so connecting would log an exception per request forever. It
            # also lets the offline agent eval run with no network at all - the
            # defaults point at localhost, and a test that connects to
            # localhost is still a test that touches the network.
            logger.debug("MCP server %r has no URL configured; skipping it", name)
            continue
        try:
            tools.extend(await client.get_tools(server_name=name))
        except Exception:
            logger.exception("MCP server %r unavailable; continuing without its tools", name)

    return tools
