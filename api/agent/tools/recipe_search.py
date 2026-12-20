"""
Recipe search as a tool the planning agent can call.

Built by a factory that closes over the retriever, the user id, the user's
allergies and the search scope. The alternative - a module-level tool taking
``user_id`` as an argument - would let the model choose whose recipes to read.
The model gets to choose the *query*; it never gets to choose the identity,
relax the allergen filter, or widen the scope past the user's own uploads.

``include_public`` is fixed at construction for the same reason identity is.
A public recipe is another user's uploaded text, and uploaded text reaches the
model as retrieved context - indirect prompt injection. A model that can set
the flag itself can be talked into opening that channel by the very text the
flag lets in, so the decision belongs to the request.

The tool returns formatted text rather than raw documents because that is what
goes into the model's context, and it carries citations so a generated plan can
say which of the user's recipes it drew on.
"""

from __future__ import annotations

from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field

from observability.logger import logger
from rags.retriever import RecipeRetriever, SearchOutcome

MAX_CONTENT_CHARS = 700


class RecipeSearchInput(BaseModel):
    query: str = Field(
        description=(
            "What to look for, in natural language. Describe the dish, "
            "ingredients or style, e.g. 'quick weeknight chicken' or "
            "'something with chickpeas and spinach'."
        )
    )
    top_k: int = Field(default=4, ge=1, le=10, description="How many recipes to return.")
    max_prep_minutes: int | None = Field(
        default=None, description="Only recipes that take at most this long, if stated."
    )
    cuisine: str | None = Field(default=None, description="Narrow to one cuisine, e.g. 'thai'.")


def format_outcome(outcome: SearchOutcome) -> str:
    """Render hits for the model: compact, numbered, with citations."""
    if not outcome.hits:
        return (
            "No matching recipes found in the user's collection. Fall back to "
            "general knowledge, and say that the suggestion is not from their "
            "own recipes."
        )

    blocks: list[str] = []
    for position, hit in enumerate(outcome.hits, start=1):
        details = []
        if hit.cuisine:
            details.append(hit.cuisine)
        if hit.prep_minutes:
            details.append(f"{hit.prep_minutes} min")
        if hit.servings:
            details.append(f"serves {hit.servings}")
        if hit.diet_tags:
            details.append(", ".join(hit.diet_tags))
        header = f"[{position}] {hit.title}"
        if details:
            header += f" - {' | '.join(details)}"

        body = hit.content.strip()[:MAX_CONTENT_CHARS]
        # The ingredient chunk is usually the most useful second span.
        for extra in hit.extra_chunks[:1]:
            remaining = MAX_CONTENT_CHARS - len(body)
            if remaining > 120:
                body += "\n" + extra.strip()[:remaining]

        if hit.allergens:
            # Stated explicitly so the model does not have to infer it, and so
            # a plan that uses the recipe can be checked against it.
            body += f"\nContains: {', '.join(hit.allergens)}"

        blocks.append(f"{header}\nSource: {hit.citation()}\n{body}")

    return "\n\n".join(blocks)


def build_recipe_search_tool(
    retriever: RecipeRetriever,
    *,
    user_id: str,
    exclude_allergens: list[str] | None = None,
    include_public: bool = False,
) -> StructuredTool:
    """Create a per-request recipe search tool bound to one user and one scope."""
    excluded = list(exclude_allergens or [])
    public = bool(include_public)

    async def _search(
        query: str,
        top_k: int = 4,
        max_prep_minutes: int | None = None,
        cuisine: str | None = None,
    ) -> str:
        try:
            outcome = await retriever.user_recipes(
                user_id,
                query,
                top_k=top_k,
                # Both fixed at construction. The model cannot widen either, so
                # it can neither retrieve a recipe the user must not eat nor
                # pull another user's uploaded text into its own context.
                include_public=public,
                exclude_allergens=excluded,
                max_prep_minutes=max_prep_minutes,
                cuisines=[cuisine] if cuisine else [],
            )
        except Exception:
            logger.exception("Recipe search failed for user %s", user_id)
            # A tool must not raise into the agent loop: the model should be
            # told the tool is unavailable and carry on without it.
            return "Recipe search is unavailable right now. Continue without it."

        return format_outcome(outcome)

    scope = (
        "this user's own recipes, plus recipes other users have shared publicly"
        if public
        else "this user's own recipe collection"
    )
    description = (
        f"Search {scope} for dishes matching a description. Use it before "
        "suggesting meals, so the plan is built from recipes the user actually "
        "has."
    )
    if excluded:
        description += f" Recipes containing {', '.join(excluded)} are excluded automatically."

    return StructuredTool.from_function(
        coroutine=_search,
        name="search_recipes",
        description=description,
        args_schema=RecipeSearchInput,
    )
