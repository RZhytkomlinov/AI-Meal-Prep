"""
The model chooses the query, never the scope.

``search_recipes`` used to take ``include_public`` as a tool argument, so the
model itself decided whether to pull other users' uploaded recipes into its own
context. That is the indirect prompt-injection channel: the text admitted by the
flag is exactly the text that could argue for the flag being set. The scope is
now fixed when the tool is built, from the request body, alongside identity and
the allergen filter.
"""

from __future__ import annotations

from typing import Any

import agent.tools as agent_tools
from agent.tools import build_tools
from agent.tools.recipe_search import build_recipe_search_tool
from rags.retriever import SearchOutcome
from schemas.agent import RunRequest

EXPECTED_ARGUMENTS = {"query", "top_k", "max_prep_minutes", "cuisine"}


class RecordingRetriever:
    """Stands in for ``RecipeRetriever``, capturing the scope it was asked for."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def user_recipes(self, user_id: str, query: str, **narrowing: Any) -> SearchOutcome:
        self.calls.append({"user_id": user_id, "query": query, **narrowing})
        return SearchOutcome(hits=[])


def _tool(retriever: RecordingRetriever, *, include_public: bool = False):
    return build_recipe_search_tool(
        retriever,
        user_id="42",
        exclude_allergens=["peanut"],
        include_public=include_public,
    )


def test_the_tool_exposes_no_scope_or_identity_argument():
    """The regression test. If either reappears in the schema, the model can
    choose whose recipes it reads again."""
    schema = _tool(RecordingRetriever()).args_schema.model_json_schema()
    parameters = set(schema.get("properties", {}))

    assert parameters == EXPECTED_ARGUMENTS
    assert "include_public" not in parameters
    assert "user_id" not in parameters


async def test_the_scope_is_whatever_the_request_asked_for():
    narrow, wide = RecordingRetriever(), RecordingRetriever()

    await _tool(narrow).ainvoke({"query": "chicken"})
    await _tool(wide, include_public=True).ainvoke({"query": "chicken"})

    assert narrow.calls[0]["include_public"] is False
    assert wide.calls[0]["include_public"] is True


async def test_a_model_supplied_scope_cannot_widen_the_search():
    """A model that emits the old argument anyway must not be obeyed."""
    retriever = RecordingRetriever()

    await _tool(retriever).ainvoke({"query": "chicken", "include_public": True})

    assert retriever.calls[0]["include_public"] is False


async def test_the_identity_and_allergen_filter_are_still_bound():
    retriever = RecordingRetriever()

    await _tool(retriever).ainvoke({"query": "chicken"})

    assert retriever.calls[0]["user_id"] == "42"
    assert retriever.calls[0]["exclude_allergens"] == ["peanut"]


async def test_build_tools_passes_the_scope_through(settings, monkeypatch):
    """The whole point of the change is the value reaching the tool, so the
    wiring between the node and the factory is worth a test of its own."""

    async def no_mcp_tools(*args: Any, **kwargs: Any) -> list[Any]:
        return []

    monkeypatch.setattr(agent_tools, "get_mcp_tools_for_user", no_mcp_tools)
    retriever = RecordingRetriever()

    tools = await build_tools(
        settings,
        user_id="42",
        allergies=["peanut"],
        retriever=retriever,
        include_public=True,
    )

    search = next(tool for tool in tools if tool.name == "search_recipes")
    await search.ainvoke({"query": "chicken"})

    assert retriever.calls[0]["include_public"] is True


def test_the_request_body_defaults_to_the_narrow_scope():
    request = RunRequest(session_id="s1", request_text="plan my week")

    assert request.include_public_recipes is False
