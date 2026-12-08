"""
Graph shape and the deterministic allergen guard.

No model is called here: the guard is plain Python, which is the point of
having it. ``evaluate_plan_node`` is the only thing standing between a
hallucinated ingredient and a user who is allergic to it.

Two tests are marked xfail. They describe behaviour that is wrong today and
are the acceptance criteria for the next phase - they will start passing when
the guard fails closed and the allergen matching stops using substrings.
"""

from __future__ import annotations

import pytest

from agent.graph import build_graph
from agent.nodes.evaluate import evaluate_plan_node
from agent.nodes.router import route_after_evaluation, route_after_human_review

EXPECTED_NODES = {
    "classify_intent",
    "generate_plan",
    "swap_meal",
    "evaluate_plan",
    "build_grocery_list",
    "review_grocery_list",
    "finalize",
}


def _plan(*ingredient_sets: list[str]) -> dict:
    return {
        "days": [
            {
                "day": f"Day {i}",
                "breakfast": {"name": "x", "ingredients": ingredients},
                "lunch": {"name": "y", "ingredients": []},
                "dinner": {"name": "z", "ingredients": []},
            }
            for i, ingredients in enumerate(ingredient_sets)
        ]
    }


def test_graph_compiles_with_expected_nodes():
    graph = build_graph()
    assert EXPECTED_NODES <= set(graph.get_graph().nodes)


def test_clean_plan_passes_the_guard():
    state = {"allergies": ["peanut"], "week_plan": _plan(["rice", "chicken breast"])}
    result = evaluate_plan_node(state)
    assert result["valid"] is True
    assert result["eval_feedback"] == ""


def test_plan_containing_an_allergen_is_rejected():
    state = {"allergies": ["peanut"], "week_plan": _plan(["peanut butter", "bread"])}
    result = evaluate_plan_node(state)
    assert result["valid"] is False
    assert "peanut" in result["eval_feedback"]


def test_guard_is_case_insensitive():
    state = {"allergies": ["Peanut"], "week_plan": _plan(["PEANUT Butter"])}
    assert evaluate_plan_node(state)["valid"] is False


def test_no_allergies_always_passes():
    state = {"allergies": [], "week_plan": _plan(["peanut butter"])}
    assert evaluate_plan_node(state)["valid"] is True


def test_valid_plan_routes_onward():
    assert route_after_evaluation({"valid": True, "retries": 1}) == "pass"


def test_invalid_plan_routes_to_retry():
    assert route_after_evaluation({"valid": False, "retries": 1}) == "retry"


def test_human_review_routing():
    assert route_after_human_review({"grocery_review_status": "approved"}) == "approved"
    assert route_after_human_review({"grocery_review_status": "edited"}) == "edited"


@pytest.mark.xfail(
    reason="Phase 2: the guard fails open. After max retries it returns 'pass', "
    "shipping a plan it just rejected for containing an allergen.",
    strict=True,
)
def test_exhausted_retries_must_not_ship_an_unsafe_plan():
    assert route_after_evaluation({"valid": False, "retries": 99}) != "pass"


@pytest.mark.xfail(
    reason="Phase 2: substring matching. 'nut' matches coconut and nutmeg, "
    "which are unrelated, and misses derived names like satay.",
    strict=True,
)
def test_allergen_matching_should_not_be_substring_based():
    false_positive = evaluate_plan_node(
        {"allergies": ["nut"], "week_plan": _plan(["coconut milk"])}
    )
    false_negative = evaluate_plan_node(
        {"allergies": ["peanut"], "week_plan": _plan(["satay sauce"])}
    )
    assert false_positive["valid"] is True
    assert false_negative["valid"] is False
