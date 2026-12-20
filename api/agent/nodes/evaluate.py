"""
The allergen guard.

This node is the whole reason the project does not simply ask a model to avoid
allergens and hope. It is deterministic Python, so a hard dietary constraint is
a property of the system rather than a suggestion in a prompt.

Two defects are fixed here.

**It used substring matching.** ``if allergy in ingredient`` flags coconut and
nutmeg for a tree-nut allergy and misses satay for a peanut one. It now uses
``rags.allergens``, which matches on word boundaries against an explicit alias
list per allergen, with negative terms and "free-from" handling.

**It failed open.** ``route_after_evaluation`` returned ``"pass"`` once the
retry budget ran out, which shipped a plan the guard had just rejected for
containing an allergen - the single worst behaviour in the system. Exhausting
retries is now a terminal, reported failure.
"""

from __future__ import annotations

from agent.graph_schemas import WeekPlan
from agent.state import MealPlanState
from observability.logger import logger
from rags.allergens import find_violations, normalise_allergen


def _plan_from_state(state: MealPlanState) -> WeekPlan | None:
    raw = state.get("week_plan")
    if not raw:
        return None
    try:
        return WeekPlan.model_validate(raw)
    except Exception:
        # A plan that will not validate cannot be checked, so it cannot be
        # trusted. Treated as a failure rather than waved through.
        logger.exception("week_plan does not validate; treating as unsafe")
        return None


def _feedback(violations: dict[str, list[str]]) -> str:
    """Specific, actionable feedback naming the offending lines.

    "Plan contains allergens: milk" tells the generator very little. Naming
    the exact ingredient lines gives it something to act on.
    """
    parts = []
    for allergen, lines in sorted(violations.items()):
        shown = ", ".join(f"'{line}'" for line in lines[:4])
        parts.append(f"{allergen} (found in {shown})")
    return (
        "This plan is REJECTED. It contains ingredients the user cannot eat: "
        + "; ".join(parts)
        + ". Replace the affected meals entirely - do not simply remove the "
        "ingredient, because the dish will no longer work. Do not substitute "
        "another form of the same allergen."
    )


def evaluate_plan_node(state: MealPlanState) -> MealPlanState:
    """Check the plan against the user's hard constraints.

    Returns ``valid`` plus, on failure, the violations and the feedback the
    generator will see on its next attempt.
    """
    allergies = [allergy for allergy in state.get("allergies", []) if str(allergy).strip()]
    plan = _plan_from_state(state)

    if plan is None:
        return {
            "valid": False,
            "violations": {},
            "eval_feedback": (
                "The previous output was not a valid week plan. Return a plan "
                "matching the required structure exactly."
            ),
        }

    if not allergies:
        return {"valid": True, "eval_feedback": "", "violations": {}}

    violations = find_violations(allergies, plan.ingredient_lines())

    if violations:
        logger.info(
            "Guard rejected plan for user %s: %s",
            state.get("user_id"),
            {allergen: len(lines) for allergen, lines in violations.items()},
        )
        return {
            "valid": False,
            "violations": violations,
            "eval_feedback": _feedback(violations),
        }

    return {"valid": True, "eval_feedback": "", "violations": {}}


def blocked_node(state: MealPlanState) -> MealPlanState:
    """Terminal state when no safe plan could be produced.

    Reached only when the guard rejected every attempt. The run ends here with
    an explanation instead of returning the last rejected plan.
    """
    violations = state.get("violations", {})
    allergens = ", ".join(sorted(violations)) or "a dietary constraint"
    retries = state.get("retries", 0)

    logger.warning(
        "Blocking run for user %s after %d attempt(s); unresolved: %s",
        state.get("user_id"),
        retries,
        allergens,
    )

    return {
        "blocked": True,
        "blocked_reason": (
            f"Could not produce a plan free of {allergens} after {retries} "
            "attempts. Nothing has been saved. Try narrowing the request, or "
            "check that your recorded allergies are correct."
        ),
        # The rejected plan is deliberately cleared: an unsafe plan must not be
        # returned to the caller even alongside a warning, because a client
        # that ignores status fields would render it.
        "week_plan": {},
        "grocery_list": {},
        "valid": False,
    }


def unknown_allergy_terms(allergies: list[str]) -> list[str]:
    """Allergies with no entry in the taxonomy.

    These still match literally, but with no alias expansion - so "jackfruit"
    catches "jackfruit" and not "jack fruit". Surfacing them lets the UI
    suggest a canonical term rather than silently under-protecting.
    """
    return sorted(
        {
            str(allergy).strip()
            for allergy in allergies
            if str(allergy).strip() and normalise_allergen(str(allergy)) is None
        }
    )
