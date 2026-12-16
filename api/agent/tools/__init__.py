"""Tools available to the planning agent, all bound to one user."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from langchain_core.tools import BaseTool

from agent.tools.recipe_search import build_recipe_search_tool
from config.logger import logger
from config.settings import Settings
from mcp_client.client import get_mcp_tools as _get_mcp_tools
from rags.retriever import RecipeRetriever

__all__ = ["build_tools", "get_mcp_tools_for_user", "retriever_from_config", "user_id_from"]


async def get_mcp_tools_for_user(
    settings: Settings, server_names: list[str], *, user_id: str
) -> list[BaseTool]:
    return await _get_mcp_tools(settings, server_names, user_id=user_id)


def retriever_from_config(config: Mapping[str, Any] | None) -> RecipeRetriever | None:
    """Pull the recipe retriever out of the run config.

    It travels in ``configurable`` rather than in graph state because state is
    checkpointed: a live search client is not JSON-serialisable, and putting
    one in state would break persistence the moment the graph suspended for
    the human review step.
    """
    return ((config or {}).get("configurable") or {}).get("retriever")


def user_id_from(state: Mapping[str, Any], config: Mapping[str, Any] | None = None) -> str:
    """User id from state, falling back to the config.

    State is the normal source; the config carries it too so a node reached
    before state is populated still knows who it is acting for.
    """
    user_id = str(state.get("user_id") or "")
    if user_id:
        return user_id
    return str(((config or {}).get("configurable") or {}).get("user_id") or "")


async def build_tools(
    settings: Settings,
    *,
    user_id: str,
    allergies: list[str] | None = None,
    retriever: RecipeRetriever | None = None,
) -> list[BaseTool]:
    """The generator's toolset: recipe search plus the MCP tool servers.

    Recipe search is constructed here rather than imported as a module-level
    tool, because it has to be bound to this user and this user's allergies -
    the model must not be able to choose either.
    """
    tools: list[BaseTool] = []
    tools.extend(await get_mcp_tools_for_user(settings, ["nutrition", "pantry"], user_id=user_id))

    if retriever is not None:
        tools.append(
            build_recipe_search_tool(
                retriever,
                user_id=user_id,
                # Fixed at construction: the model cannot widen this, so it
                # cannot retrieve a recipe the user must not eat.
                exclude_allergens=list(allergies or []),
            )
        )
    else:
        logger.debug("No retriever supplied; recipe search unavailable this run")

    return tools
