"""
Deterministic ingredient extraction.

The grocery node used to read ``state["_pending_ingredients"]``, a key nothing
in the graph ever wrote, so the shopping list was always empty. This node is
the missing step, and it is plain Python on purpose: summing quantities and
subtracting pantry stock is arithmetic, and asking a model to do arithmetic
over 21 meals is slower, costlier and less reliable than doing it.

Pantry matching is conservative. An item counts as in stock only when the
names match after normalisation, or one clearly contains the other as a whole
word. "chicken" in the pantry does not cover "chicken stock", because
wrongly treating something as in stock means the user gets to the kitchen
without it.
"""

from __future__ import annotations

import re
from typing import Any

from agent.graph_schemas import AggregatedIngredient, WeekPlan, aggregate
from agent.state import MealPlanState
from observability.logger import logger

# Words that carry no identity and only get in the way of matching.
_NOISE = re.compile(
    r"\b(fresh|dried|frozen|tinned|canned|chopped|diced|sliced|minced|grated|"
    r"ground|whole|large|small|medium|ripe|raw|cooked|boneless|skinless|"
    r"free[- ]range|organic|extra|virgin|plain|unsalted|salted)\b"
)
_PUNCT = re.compile(r"[^a-z0-9\s]")


def normalise_name(name: str) -> str:
    """Reduce an ingredient name to its identity for comparison."""
    text = _PUNCT.sub(" ", str(name).lower())
    text = _NOISE.sub(" ", text)
    # Crude singularisation: enough for pantry matching, and it deliberately
    # leaves words like "grass" alone.
    words = []
    for word in text.split():
        if len(word) > 3 and word.endswith("es") and not word.endswith(("ses", "zes")):
            words.append(word[:-2])
        elif len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
            words.append(word[:-1])
        else:
            words.append(word)
    return " ".join(words).strip()


def _pantry_names(pantry: dict[str, Any] | None) -> list[str]:
    if not pantry:
        return []
    items = pantry.get("items") or []
    names = []
    for entry in items:
        if isinstance(entry, dict):
            raw = entry.get("name")
        else:
            raw = entry
        if raw and str(raw).strip():
            names.append(str(raw))
    return names


def _matches_pantry(ingredient_name: str, pantry_names: list[str]) -> str | None:
    """Return the pantry entry that covers this ingredient, or None."""
    target = normalise_name(ingredient_name)
    if not target:
        return None

    target_words = set(target.split())
    for raw in pantry_names:
        candidate = normalise_name(raw)
        if not candidate:
            continue
        if candidate == target:
            return raw
        # Containment in one direction only: the pantry entry must be at
        # least as specific as the ingredient. Having "olive oil" covers a
        # recipe asking for "oil"; having generic "oil" does NOT cover
        # "olive oil", because it might be sunflower. Marking something in
        # stock when it is not is the failure that strands the user
        # mid-recipe, so the vaguer direction is rejected.
        candidate_words = set(candidate.split())
        if target_words and target_words <= candidate_words:
            return raw
    return None


def extract_ingredients_node(state: MealPlanState) -> MealPlanState:
    """Aggregate the week's ingredients and remove what is already in stock."""
    raw_plan = state.get("week_plan")
    if not raw_plan:
        return {"pending_ingredients": []}

    try:
        plan = WeekPlan.model_validate(raw_plan)
    except Exception:
        logger.exception("Cannot extract ingredients: week_plan does not validate")
        return {"pending_ingredients": []}

    aggregated: list[AggregatedIngredient] = aggregate(plan)
    pantry_names = _pantry_names(state.get("pantry"))

    needed: list[dict[str, Any]] = []
    in_pantry: list[str] = []

    for item in aggregated:
        covered_by = _matches_pantry(item.name, pantry_names)
        if covered_by is not None:
            in_pantry.append(item.name)
            continue
        needed.append(item.model_dump())

    logger.info(
        "Extracted %d distinct ingredient(s) from %d meal(s); %d already in pantry",
        len(aggregated),
        len(plan.all_meals()),
        len(in_pantry),
    )

    return {
        "pending_ingredients": needed,
        # Carried so the grocery list can show what was skipped and why,
        # instead of the user wondering where an ingredient went.
        "grocery_list": {"already_in_pantry": sorted(in_pantry)},
        "citations": plan.source_recipe_ids(),
    }
