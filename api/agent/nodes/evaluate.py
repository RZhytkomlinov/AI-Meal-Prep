import json

from agent.state import MealPlanState


def _extract_ingredients(week_plan) -> list[str]:
    plan = week_plan if isinstance(week_plan, dict) else json.loads(week_plan)
    ingredients = []
    for day in plan.get("days", []):
        for meal_key in ("breakfast", "lunch", "dinner"):
            meal = day.get(meal_key)
            if isinstance(meal, dict):
                ingredients += meal.get("ingredients", [])
    return [i.lower() for i in ingredients]


def evaluate_plan_node(state: MealPlanState) -> dict:
    """Deterministic rules engine, not another LLM call - this is what makes the
    allergy constraint an actual guarantee instead of a prompt suggestion."""
    allergies = [a.lower() for a in state.get("allergies", [])]
    ingredients = _extract_ingredients(state["week_plan"])

    violations = [a for a in allergies if any(a in ing for ing in ingredients)]

    if violations:
        return {
            "valid": False,
            "eval_feedback": f"Plan contains allergens: {', '.join(violations)}. Replace those meals entirely.",
        }
    return {"valid": True, "eval_feedback": ""}
