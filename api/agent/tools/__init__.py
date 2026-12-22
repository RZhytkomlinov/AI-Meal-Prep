"""Tools available to the planning agent, all bound to one user."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from langchain_core.tools import BaseTool

from agent.tools.recipe_search import build_recipe_search_tool
from config.settings import Settings
from mcp_client.client import get_mcp_tools as _get_mcp_tools
from observability.logger import logger
from rags.retriever import RecipeRetriever
from safety import ContentSafety

__all__ = [
    "build_tools",
    "get_mcp_tools_for_user",
    "retriever_from_config",
    "safety_from_config",
    "user_id_from",
]


async def get_mcp_tools_for_user(
    settings: Settings, server_names: list[str], *, user_id: str
) -> list[BaseTool]:
    return await _get_mcp_tools(settings, server_names, user_id=user_id)


def retriever_from_config(config: Mapping[str, Any]) -> RecipeRetriever | None:
    """Pull the recipe retriever out of the run config.

    It travels in ``configurable`` rather than in graph state because state is
    checkpointed: a live search client is not JSON-serialisable, and putting
    one in state would break persistence the moment the graph suspended for
    the human review step.
    """
    return (config.get("configurable") or {}).get("retriever")


def safety_from_config(config: Mapping[str, Any]) -> ContentSafety | None:
    """Pull Content Safety out of the run config, for the same reason the
    retriever travels there: it holds a live SDK client, and graph state is
    checkpointed as JSON."""
    return (config.get("configurable") or {}).get("safety")


def user_id_from(state: Mapping[str, Any], config: Mapping[str, Any]) -> str:
    """User id from state, falling back to the config.

    State is the normal source; the config carries it too so a node reached
    before state is populated still knows who it is acting for.
    """
    user_id = str(state.get("user_id") or "")
    if user_id:
        return user_id
    return str((config.get("configurable") or {}).get("user_id") or "")


async def build_tools(
    settings: Settings,
    *,
    user_id: str,
    allergies: list[str],
    retriever: RecipeRetriever | None,
    include_public: bool = False,
    safety: ContentSafety | None = None,
) -> list[BaseTool]:
    """The generator's toolset: recipe search plus the MCP tool servers.

    Recipe search is constructed here rather than imported as a module-level
    tool, because it has to be bound to this user, this user's allergies and
    this run's search scope - the model must not be able to choose any of them.
    """
    tools: list[BaseTool] = []
    tools.extend(await get_mcp_tools_for_user(settings, ["nutrition", "pantry"], user_id=user_id))

    if retriever is not None:
        tools.append(
            build_recipe_search_tool(
                retriever,
                user_id=user_id,
                # Both fixed at construction: the model cannot widen either, so
                # it can neither retrieve a recipe the user must not eat nor
                # reach another user's uploaded text.
                exclude_allergens=list(allergies),
                include_public=include_public,
                # Retrieved recipe text is untrusted text reaching the model.
                # Shielded between retrieval and the prompt; see the module
                # docstring in agent/tools/recipe_search.py.
                safety=safety,
            )
        )
    else:
        logger.debug("No retriever supplied; recipe search unavailable this run")

    return tools
