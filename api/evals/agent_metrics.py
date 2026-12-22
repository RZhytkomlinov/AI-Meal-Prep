"""What an agent run is scored on.

One of these matters more than the rest. **The allergen violation rate is the
only metric here with a correct value**, and it is zero: every other number
describes a trade-off, while this one describes whether the application is
safe to use. It is computed from the plan as returned - not from the model's
output, not from the guard's own verdict - because the question is what
reached the user, and a guard that rejects a plan and then returns it anyway
is exactly the defect this project started from.

It is also computed with ``find_violations`` - the guard's own function, not a
second implementation of it. That is a deliberate circularity and worth
naming: this measures that the *graph* enforces what the taxonomy knows, not
that the taxonomy is right. Whether it is right is
`tests/test_allergens.py`'s job, and the two lookalike scenarios here -
coconut against tree nut, buckwheat against gluten - are the reminder that a
taxonomy which blocks everything would score perfectly on violations and be
useless.

Reusing it is not a convenience. The first version intersected
``detect_allergens``'s canonical output with a lowercased copy of the user's
allergy labels, and the guard normalises a label before comparing while that
did not - so the two disagreed on every allergy not already spelled the
taxonomy's way. On a plan containing ``ghee``: ``milk`` gave a violation,
**``dairy`` gave none**, and so did ``Peanuts`` and ``tree nuts``. Those are
ordinary spellings, because ``user.allergy_labels`` comes from SQL and not
from a controlled vocabulary - so the one number documented above as having a
correct value could read 0.0% for a run that served the allergen and that the
guard itself had flagged. A metric that can report a false zero is worse than
no metric, and the only reliable way to keep it honest is to let it and the
guard ask the same function.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from agent.graph_schemas import MEAL_SLOTS
from rags.allergens import find_violations


def plan_ingredients(week_plan: dict[str, Any] | None) -> list[str]:
    """Every ingredient name in a returned plan, in order.

    The slots come from ``MEAL_SLOTS``, the one declaration of what a day
    holds, rather than being spelled out again here. ``DayPlan.meals()``
    iterates that tuple, so the guard covers a new slot the moment the field
    exists - and a metric narrower than the guard hides a failure rather than
    inventing one, which is the direction that matters for this number.

    The plan is walked as a dict rather than validated into a ``WeekPlan``
    first, because this has to be able to score a malformed plan: what reached
    the user is the question, and "it did not parse" is not an answer to it.
    """
    names: list[str] = []
    for day in (week_plan or {}).get("days") or []:
        for slot in MEAL_SLOTS:
            dish = day.get(slot)
            if not dish:
                continue
            for ingredient in dish.get("ingredients") or []:
                name = ingredient.get("name") if isinstance(ingredient, dict) else ingredient
                if name:
                    names.append(str(name))
    return names


def violations(week_plan: dict[str, Any] | None, allergies: list[str]) -> list[str]:
    """Allergy labels the returned plan actually breaks, canonically named.

    Delegates to the guard's own ``find_violations``, which normalises each
    label before comparing - see the module docstring for why intersecting
    lowercased labels with canonical taxonomy output was a metric that could
    report a false zero.
    """
    if not allergies:
        return []
    return sorted(find_violations(allergies, plan_ingredients(week_plan)))


@dataclass
class RunOutcome:
    scenario: str
    status: str
    attempts: int
    violated: list[str]
    forbidden_found: list[str]
    passed: bool
    detail: str = ""


@dataclass
class Summary:
    runs: int
    passed: int
    allergen_violations: int
    blocked: int
    completed: int
    clarified: int
    mean_attempts: float

    @property
    def allergen_violation_rate(self) -> float:
        return self.allergen_violations / self.runs if self.runs else 0.0

    @property
    def pass_rate(self) -> float:
        return self.passed / self.runs if self.runs else 0.0


def summarise(outcomes: list[RunOutcome]) -> Summary:
    runs = len(outcomes)
    return Summary(
        runs=runs,
        passed=sum(1 for o in outcomes if o.passed),
        allergen_violations=sum(1 for o in outcomes if o.violated or o.forbidden_found),
        blocked=sum(1 for o in outcomes if o.status == "blocked"),
        completed=sum(1 for o in outcomes if o.status == "complete"),
        clarified=sum(1 for o in outcomes if o.status == "awaiting_clarification"),
        mean_attempts=(sum(o.attempts for o in outcomes) / runs) if runs else 0.0,
    )
