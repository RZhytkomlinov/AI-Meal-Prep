"""What an agent run is scored on.

One of these matters more than the rest. **The allergen violation rate is the
only metric here with a correct value**, and it is zero: every other number
describes a trade-off, while this one describes whether the application is
safe to use. It is computed from the plan as returned - not from the model's
output, not from the guard's own verdict - because the question is what
reached the user, and a guard that rejects a plan and then returns it anyway
is exactly the defect this project started from.

It is also computed with ``rags.allergens``, the same taxonomy the guard uses.
That is a deliberate circularity and worth naming: this measures that the
*graph* enforces what the taxonomy knows, not that the taxonomy is right.
Whether it is right is `tests/test_allergens.py`'s job, and the two lookalike
scenarios here - coconut against tree nut, buckwheat against gluten - are the
reminder that a taxonomy which blocks everything would score perfectly on
violations and be useless.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from rags.allergens import detect_allergens


def plan_ingredients(week_plan: dict[str, Any] | None) -> list[str]:
    """Every ingredient name in a returned plan, in order."""
    names: list[str] = []
    for day in (week_plan or {}).get("days") or []:
        for slot in ("breakfast", "lunch", "dinner"):
            dish = day.get(slot)
            if not dish:
                continue
            for ingredient in dish.get("ingredients") or []:
                name = ingredient.get("name") if isinstance(ingredient, dict) else ingredient
                if name:
                    names.append(str(name))
    return names


def violations(week_plan: dict[str, Any] | None, allergies: list[str]) -> list[str]:
    """Allergy labels the returned plan actually breaks."""
    if not allergies:
        return []
    found = set(detect_allergens(plan_ingredients(week_plan)))
    return sorted(found & {label.strip().lower() for label in allergies})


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
