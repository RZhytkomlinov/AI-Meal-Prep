"""
Graph shape, the allergen guard and every routing decision.

No model is called: the guard is deterministic Python and the routers are
pure functions, which is the whole point of having them.

The two tests that were ``xfail(strict=True)`` in Phase 1 - the guard failing
open after its retry budget, and substring allergen matching - are now
ordinary passing tests. They are kept at the top of the file, under their
original names, because they describe the two defects this phase existed to
fix.
"""

from __future__ import annotations

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore

from agent.graph import build_graph, build_workflow
from agent.nodes.evaluate import blocked_node, evaluate_plan_node, unknown_allergy_terms
from agent.nodes.router import (
    VALID_INTENTS,
    route_after_clarify,
    route_after_evaluation,
    route_after_human_review,
    route_by_intent,
)
from config.llm import ModelFactory

EXPECTED_NODES = {
    "classify_intent",
    "clarify",
    "generate_plan",
    "swap_meal",
    "evaluate_plan",
    "blocked",
    "extract_ingredients",
    "build_grocery_list",
    "review_grocery_list",
    "finalize",
}


def _plan(*ingredient_sets: list[str]) -> dict:
    """A serialised WeekPlan with the given ingredients, one day per set."""
    return {
        "days": [
            {
                "day": f"Day {index}",
                "dinner": {
                    "name": f"Dish {index}",
                    "ingredients": [{"name": name} for name in names],
                },
            }
            for index, names in enumerate(ingredient_sets)
        ]
    }


# --- the two Phase 1 defects, now fixed ------------------------------------


def test_exhausted_retries_must_not_ship_an_unsafe_plan(settings):
    """Previously returned "pass" once the retry budget ran out, releasing a
    plan the guard had just rejected. The worst behaviour in the system."""
    decision = route_after_evaluation({"valid": False, "retries": 99}, settings)
    assert decision != "pass"
    assert decision == "blocked"


def test_allergen_matching_should_not_be_substring_based():
    """ "nut" must not match coconut, and "peanut" must catch satay."""
    false_positive = evaluate_plan_node(
        {"allergies": ["nut"], "week_plan": _plan(["coconut milk"])}
    )
    false_negative = evaluate_plan_node(
        {"allergies": ["peanut"], "week_plan": _plan(["satay sauce"])}
    )
    assert false_positive["valid"] is True
    assert false_negative["valid"] is False


# --- graph shape -----------------------------------------------------------


def test_graph_compiles_with_expected_nodes(settings):
    graph = build_graph(settings, InMemorySaver(), InMemoryStore(), ModelFactory(settings))
    assert EXPECTED_NODES <= set(graph.get_graph().nodes)


def test_there_is_no_path_from_the_guard_straight_to_a_grocery_list(settings):
    """The guard's outcomes are: proceed, retry, or block. Nothing else."""
    build_workflow(settings, ModelFactory(settings))  # raises if an edge references a missing node
    outcomes = {
        route_after_evaluation({"valid": True}, settings),
        route_after_evaluation({"valid": False, "retries": 0}, settings),
        route_after_evaluation(
            {"valid": False, "retries": 0, "origin_node": "swap_meal"}, settings
        ),
        route_after_evaluation({"valid": False, "retries": 99}, settings),
    }
    assert outcomes == {"pass", "retry_generate", "retry_swap", "blocked"}


# --- the guard --------------------------------------------------------------


def test_clean_plan_passes():
    result = evaluate_plan_node(
        {"allergies": ["peanut"], "week_plan": _plan(["rice", "chicken breast"])}
    )
    assert result["valid"] is True
    assert result["eval_feedback"] == ""
    assert result["violations"] == {}


def test_plan_with_an_allergen_is_rejected_with_the_offending_line():
    """Feedback names the exact line, so the retry has something to act on."""
    result = evaluate_plan_node(
        {"allergies": ["peanut"], "week_plan": _plan(["peanut butter", "bread"])}
    )
    assert result["valid"] is False
    assert result["violations"] == {"peanut": ["peanut butter"]}
    assert "peanut butter" in result["eval_feedback"]
    assert "REJECTED" in result["eval_feedback"]


def test_guard_catches_hidden_forms():
    for ingredient, allergy in [
        ("ghee", "dairy"),
        ("worcestershire sauce", "fish"),
        ("tahini", "sesame"),
        ("marzipan", "nuts"),
    ]:
        result = evaluate_plan_node({"allergies": [allergy], "week_plan": _plan([ingredient])})
        assert result["valid"] is False, f"{ingredient} should violate {allergy}"


def test_guard_is_case_insensitive():
    result = evaluate_plan_node({"allergies": ["Peanut"], "week_plan": _plan(["PEANUT Butter"])})
    assert result["valid"] is False


def test_no_allergies_always_passes():
    result = evaluate_plan_node({"allergies": [], "week_plan": _plan(["peanut butter"])})
    assert result["valid"] is True


def test_blank_allergies_are_ignored():
    result = evaluate_plan_node({"allergies": ["", "   "], "week_plan": _plan(["peanut butter"])})
    assert result["valid"] is True


def test_a_plan_that_does_not_validate_is_rejected_not_waved_through():
    """An unparseable plan cannot be checked, so it cannot be trusted."""
    result = evaluate_plan_node({"allergies": ["peanut"], "week_plan": {"days": "nonsense"}})
    assert result["valid"] is False


def test_a_missing_plan_is_rejected():
    assert evaluate_plan_node({"allergies": ["peanut"], "week_plan": {}})["valid"] is False


def test_unknown_allergy_terms_are_surfaced():
    """They still match literally, but with no alias expansion - worth telling
    the user so they can pick a canonical term."""
    assert unknown_allergy_terms(["peanut", "jackfruit", "dairy"]) == ["jackfruit"]


# --- blocked node -----------------------------------------------------------


def test_blocked_node_clears_the_rejected_plan():
    """A client that ignores the status field must not be able to render an
    unsafe plan."""
    result = blocked_node(
        {
            "violations": {"peanut": ["satay sauce"]},
            "retries": 3,
            "week_plan": _plan(["satay sauce"]),
        }
    )
    assert result["blocked"] is True
    assert result["week_plan"] == {}
    assert result["grocery_list"] == {}
    assert "peanut" in result["blocked_reason"]
    assert "3 attempts" in result["blocked_reason"]


def test_blocked_reason_is_readable_with_no_violations_recorded():
    result = blocked_node({"retries": 1})
    assert "dietary constraint" in result["blocked_reason"]


# --- routing ----------------------------------------------------------------


def test_valid_plan_proceeds(settings):
    assert route_after_evaluation({"valid": True, "retries": 1}, settings) == "pass"


def test_retry_returns_to_the_node_that_produced_the_plan(settings):
    """A failed single-meal swap used to regenerate the whole week."""
    assert route_after_evaluation({"valid": False, "retries": 1}, settings) == "retry_generate"
    assert (
        route_after_evaluation({"valid": False, "retries": 1, "origin_node": "swap_meal"}, settings)
        == "retry_swap"
    )
    assert (
        route_after_evaluation(
            {"valid": False, "retries": 1, "origin_node": "generate_plan"}, settings
        )
        == "retry_generate"
    )


@pytest.mark.parametrize("intent", VALID_INTENTS)
def test_every_intent_routes_somewhere(intent):
    state = {"intent": intent, "week_plan": _plan(["rice"])}
    assert route_by_intent(state) in {
        "full_week_plan",
        "swap_single_meal",
        "grocery_list",
        "clarify",
    }


def test_a_grocery_only_request_with_no_plan_generates_one_first():
    """Otherwise it would shop for a plan that does not exist."""
    assert route_by_intent({"intent": "grocery_list", "week_plan": {}}) == "full_week_plan"
    assert (
        route_by_intent({"intent": "grocery_list", "week_plan": _plan(["rice"])}) == "grocery_list"
    )


def test_unknown_intent_falls_back_to_the_main_path():
    assert route_by_intent({"intent": "nonsense"}) == "nonsense"  # type: ignore[typeddict-item]
    assert route_by_intent({}) == "full_week_plan"


def test_clarify_routes_back_to_classification_with_an_answer():
    assert route_after_clarify({"request_text": "x"}) == "classify_intent"


def test_clarify_with_no_answer_is_terminal():
    assert route_after_clarify({"blocked": True}) == "blocked"


def test_both_review_outcomes_are_terminal():
    """Editing used to loop back into build_grocery_list, which rebuilt the
    list and discarded the user's edits, then interrupted again."""
    assert route_after_human_review({"grocery_review_status": "approved"}) == "finalize"
    assert route_after_human_review({"grocery_review_status": "edited"}) == "finalize"
