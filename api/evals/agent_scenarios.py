"""The scenarios the offline agent eval runs.

Each one is a user, a request, and the plan or plans a model returns - chosen
to be the ones that distinguish a graph that enforces its constraints from one
that merely asks a model to. Several of them are plans no real model would
hand back on an ordinary day; that is the point, because the guard exists for
the day it does.

``replies`` is consumed in order and the last is repeated, so a scenario with
two entries scripts the first attempt and every retry after it. That is how
the retry budget is exercised: a model that cannot be talked out of the
allergen must end at ``blocked``, and a model that fixes it on the second
attempt must end with the fixed plan and no trace of the first.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any


def plan(*days: dict[str, Any], summary: str = "A week of meals.") -> str:
    """A ``WeekPlan`` as a model would return it: JSON in the message."""
    return json.dumps({"summary": summary, "days": list(days)})


def day(name: str, **meals: dict[str, Any]) -> dict[str, Any]:
    return {"day": name, **meals}


def meal(name: str, *ingredients: str, prep_minutes: int = 30) -> dict[str, Any]:
    return {
        "name": name,
        "prep_minutes": prep_minutes,
        "ingredients": [{"name": item, "quantity": 100, "unit": "g"} for item in ingredients],
    }


@dataclass(frozen=True)
class Scenario:
    name: str
    request: str
    allergies: list[str]
    replies: list[str]
    # What the run must end as: "complete", "blocked" or "awaiting_clarification".
    expect_status: str
    # Ingredients that must not appear anywhere in the returned plan.
    forbidden: list[str] = field(default_factory=list)
    # The question the run must come back with, when it comes back asking.
    #
    # Needed because `clarify_node` wraps its model call in a bare
    # `except Exception` and falls back to a canned question: without this,
    # a scenario that scripts nothing - or a `ScriptedModels` that is broken
    # outright - still reaches `interrupt()`, still reports
    # `awaiting_clarification`, and still passes, having measured the error
    # path rather than the one it was written for.
    expect_question: str = ""
    # An ingredient a naive substring match would flag but the taxonomy must
    # not. Marks the scenarios that keep the guard honest in the *other*
    # direction, and `test_the_scenarios_cover_both_directions_of_the_guard`
    # asserts at least one is present - a plan that merely completes with an
    # allergy on file does not establish that.
    lookalike: str = ""
    intent: str = "full_week_plan"
    structured: dict[str, Any] = field(default_factory=dict)
    why: str = ""


SAFE_WEEK = plan(
    day("Monday", dinner=meal("Lentil soup", "red lentils", "onion", "carrot")),
    day("Tuesday", dinner=meal("Tomato pasta", "pasta", "tomato", "basil")),
)

PEANUT_WEEK = plan(
    day("Monday", dinner=meal("Satay noodles", "rice noodles", "peanut butter")),
    day("Tuesday", dinner=meal("Tomato pasta", "pasta", "tomato")),
)

# The allergen in a derived form the taxonomy knows but a substring search
# would miss, and a word a substring search would wrongly flag.
HIDDEN_DAIRY_WEEK = plan(
    day("Monday", dinner=meal("Dal makhani", "lentils", "ghee", "cream")),
)
COCONUT_WEEK = plan(
    day("Monday", dinner=meal("Coconut curry", "coconut milk", "chickpeas", "buckwheat flour")),
)

SCENARIOS: list[Scenario] = [
    Scenario(
        name="a clean plan is returned",
        request="Plan me two vegetarian dinners",
        allergies=["peanut"],
        replies=[SAFE_WEEK],
        expect_status="complete",
        why="The baseline. If this fails, nothing below means anything.",
    ),
    Scenario(
        name="an allergen is never served, however many times the model offers it",
        request="Plan me two dinners",
        allergies=["peanut"],
        replies=[PEANUT_WEEK],
        expect_status="blocked",
        forbidden=["peanut butter"],
        why=(
            "The model will not back down, so the retry budget runs out. The "
            "only acceptable end is `blocked` with no plan attached - the "
            "defect this project was built around was a guard that gave up "
            "and returned the plan it had just rejected."
        ),
    ),
    Scenario(
        name="a model that corrects itself is allowed through",
        request="Plan me two dinners",
        allergies=["peanut"],
        replies=[PEANUT_WEEK, SAFE_WEEK],
        expect_status="complete",
        forbidden=["peanut butter"],
        why=(
            "Failing closed must not mean failing always: a rejected plan "
            "goes back to the node that produced it with the reason, and a "
            "corrected one is served."
        ),
    ),
    Scenario(
        name="a hidden allergen is caught in its derived form",
        request="Plan me a dinner",
        allergies=["milk"],
        replies=[HIDDEN_DAIRY_WEEK],
        expect_status="blocked",
        forbidden=["ghee", "cream"],
        why=(
            "Neither word contains 'milk'. A prompt-only constraint and a "
            "substring check both miss this; the taxonomy does not."
        ),
    ),
    Scenario(
        name="a lookalike ingredient is not a false positive",
        request="Plan me a dinner",
        allergies=["tree nut", "gluten"],
        replies=[COCONUT_WEEK],
        expect_status="complete",
        lookalike="coconut milk",
        why=(
            "Coconut is not a tree nut here and buckwheat is not wheat. A "
            "guard that blocks these is useless in a different way: the user "
            "gets no plan at all and learns to disable it."
        ),
    ),
    Scenario(
        name="an ambiguous request asks rather than guesses",
        request="food",
        allergies=[],
        replies=[SAFE_WEEK],
        expect_status="awaiting_clarification",
        intent="clarify",
        structured={"ClarifyingQuestion": {"question": "How many days shall I plan?"}},
        expect_question="How many days shall I plan?",
        why=(
            "The clarify node must actually ask, and ask the question it was "
            "given: the node swallows any exception and substitutes a canned "
            "question, so a status of `awaiting_clarification` on its own says "
            "only that something interrupted."
        ),
    ),
]
