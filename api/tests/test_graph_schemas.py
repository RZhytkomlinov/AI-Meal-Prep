"""
The planner's typed models, and the ingredient aggregation built on them.

Aggregation is the step that replaced "the model writes a shopping list":
summing 21 meals' ingredients is arithmetic, and these tests are why it can
be trusted to code rather than to a prompt.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from agent.graph_schemas import (
    DayPlan,
    Ingredient,
    Meal,
    WeekPlan,
    aggregate,
)
from schemas.agent import (
    ClarificationAnswer,
    GroceryDecision,
    ResumeRequest,
    RunRequest,
)


def _meal(name: str, *ingredients: tuple[str, float | None, str | None]) -> Meal:
    return Meal(
        name=name,
        ingredients=[Ingredient(name=n, quantity=q, unit=u) for n, q, u in ingredients],
    )


def test_ingredient_names_are_normalised():
    assert Ingredient(name="  Chicken Thigh  ").name == "chicken thigh"
    assert Ingredient(name="x", unit="  G  ").unit == "g"


def test_empty_ingredient_name_is_rejected():
    with pytest.raises(ValidationError):
        Ingredient(name="   ")


def test_negative_quantity_is_rejected():
    with pytest.raises(ValidationError):
        Ingredient(name="flour", quantity=-5)


def test_ingredient_display():
    assert Ingredient(name="flour", quantity=200, unit="g").display() == "200g flour"
    assert Ingredient(name="salt").display() == "salt"
    assert Ingredient(name="eggs", quantity=2).display() == "2 eggs"


def test_week_plan_walks_only_the_slots_that_exist():
    plan = WeekPlan(
        days=[
            DayPlan(day="Monday", breakfast=_meal("Porridge", ("oats", 50, "g"))),
            DayPlan(day="Tuesday", dinner=_meal("Curry", ("rice", 100, "g"))),
        ]
    )
    assert len(plan.all_meals()) == 2
    assert {slot for _day, slot, _meal in plan.all_meals()} == {"breakfast", "dinner"}


def test_ingredient_lines_feed_the_allergen_guard():
    plan = WeekPlan(days=[DayPlan(day="Monday", dinner=_meal("Carbonara", ("pecorino", 60, "g")))])
    assert plan.ingredient_lines() == ["60g pecorino"]


def test_source_recipe_ids_are_collected_for_citations():
    plan = WeekPlan(
        days=[
            DayPlan(
                day="Monday",
                dinner=Meal(name="A", source_recipe_id="doc-1"),
                lunch=Meal(name="B", source_recipe_id="doc-2"),
                breakfast=Meal(name="C"),
            ),
            DayPlan(day="Tuesday", dinner=Meal(name="D", source_recipe_id="doc-1")),
        ]
    )
    assert plan.source_recipe_ids() == ["doc-1", "doc-2"]


def test_replace_meal_leaves_the_rest_of_the_week_untouched():
    """A swap must not disturb other days - the old swap path regenerated
    everything."""
    plan = WeekPlan(
        days=[
            DayPlan(day="Monday", dinner=_meal("Old", ("x", 1, None))),
            DayPlan(day="Tuesday", dinner=_meal("Keep", ("y", 2, None))),
        ]
    )
    updated = plan.replace_meal("Monday", "dinner", _meal("New", ("z", 3, None)))

    assert updated.days[0].dinner is not None
    assert updated.days[0].dinner.name == "New"
    assert updated.days[1].dinner is not None
    assert updated.days[1].dinner.name == "Keep"
    # The original is unchanged: mutating state in place makes checkpoint
    # diffs meaningless.
    assert plan.days[0].dinner is not None
    assert plan.days[0].dinner.name == "Old"


# --- aggregation -----------------------------------------------------------


def test_aggregate_sums_matching_name_and_unit():
    plan = WeekPlan(
        days=[
            DayPlan(day="Monday", dinner=_meal("A", ("flour", 200, "g"))),
            DayPlan(day="Tuesday", dinner=_meal("B", ("flour", 300, "g"))),
        ]
    )
    (item,) = aggregate(plan)
    assert item.name == "flour"
    assert item.quantity == 500
    assert item.unit == "g"


def test_aggregate_keeps_mismatched_units_separate():
    """200g and 2 cups of flour must not be silently added together."""
    plan = WeekPlan(
        days=[
            DayPlan(day="Monday", dinner=_meal("A", ("flour", 200, "g"))),
            DayPlan(day="Tuesday", dinner=_meal("B", ("flour", 2, "cup"))),
        ]
    )
    items = aggregate(plan)
    assert len(items) == 2
    assert {item.unit for item in items} == {"g", "cup"}


def test_aggregate_records_which_meals_need_each_ingredient():
    plan = WeekPlan(
        days=[
            DayPlan(day="Monday", dinner=_meal("A", ("rice", 100, "g"))),
            DayPlan(day="Tuesday", lunch=_meal("B", ("rice", 100, "g"))),
        ]
    )
    (item,) = aggregate(plan)
    assert item.used_in == ["Monday dinner", "Tuesday lunch"]


def test_aggregate_handles_quantityless_ingredients():
    plan = WeekPlan(
        days=[
            DayPlan(day="Monday", dinner=_meal("A", ("salt", None, None))),
            DayPlan(day="Tuesday", dinner=_meal("B", ("salt", None, None))),
        ]
    )
    (item,) = aggregate(plan)
    assert item.quantity is None
    assert item.display() == "salt"


def test_aggregate_treats_a_missing_quantity_as_zero_when_mixing():
    plan = WeekPlan(
        days=[
            DayPlan(day="Monday", dinner=_meal("A", ("oil", None, "ml"))),
            DayPlan(day="Tuesday", dinner=_meal("B", ("oil", 30, "ml"))),
        ]
    )
    (item,) = aggregate(plan)
    assert item.quantity == 30


def test_aggregate_is_sorted_by_name():
    plan = WeekPlan(
        days=[
            DayPlan(
                day="Monday",
                dinner=_meal("A", ("zucchini", 1, None), ("apple", 1, None)),
            )
        ]
    )
    assert [item.name for item in aggregate(plan)] == ["apple", "zucchini"]


def test_aggregate_on_an_empty_plan():
    assert aggregate(WeekPlan()) == []


def test_week_plan_ignores_unknown_fields():
    """Models add fields; a stored plan from an older run must still load."""
    plan = WeekPlan.model_validate(
        {"days": [{"day": "Monday", "dinner": {"name": "A", "vibe": "cosy"}}], "era": "old"}
    )
    assert plan.days[0].dinner is not None
    assert plan.days[0].dinner.name == "A"


# --- the API's resume contract, which used to be a docstring only -------------


def test_a_resume_must_carry_exactly_one_kind_of_answer():
    """``ResumeRequest`` has promised "exactly one" since it was written.

    Neither was already refused, by ``resume_value``. Both was refused nowhere,
    and the two code paths disagreed about which one wins: ``resume_value``
    returns the decision, while the route charges the expensive allowance and
    screens the text whenever a clarification is present. A request carrying
    both was therefore charged for a regeneration it did not perform - and a
    user at their expensive limit was refused a plain grocery decision, which
    is precisely the stranded checkpoint the route is built to avoid.
    """
    with pytest.raises(ValidationError, match="exactly one"):
        ResumeRequest(
            session_id="s",
            decision=GroceryDecision(action="approve"),
            clarification=ClarificationAnswer(answer="two people"),
        )

    with pytest.raises(ValidationError, match="exactly one"):
        ResumeRequest(session_id="s")

    # And one of each is still fine.
    assert ResumeRequest(
        session_id="s", decision=GroceryDecision(action="approve")
    ).resume_value() == {"action": "approve", "edited_list": None}
    assert ResumeRequest(
        session_id="s", clarification=ClarificationAnswer(answer="two people")
    ).resume_value() == {"answer": "two people"}


def test_an_edit_must_carry_the_edited_list():
    """``edited_list`` was documented as required for an edit and was not.

    ``review_grocery_list_node`` treats a missing list as approval of what was
    shown - the right fallback inside the graph, where the alternative is a
    stuck run. Through the API it meant ``{"action": "edit"}`` with no list
    answered ``status: complete`` with the original list and said nothing about
    the edits never having been applied.
    """
    with pytest.raises(ValidationError, match="edited_list"):
        GroceryDecision(action="edit")

    with pytest.raises(ValidationError, match="edited_list"):
        GroceryDecision(action="edit", edited_list={})

    assert GroceryDecision(action="edit", edited_list={"items": []}).edited_list == {"items": []}


def test_the_run_request_carries_no_knob_that_nothing_reads():
    """``stream: bool`` was described as the way to opt out of streaming and
    was read by nothing: the endpoint decides. Kept as a test because the
    tempting fix is to re-add the field rather than wire it up."""
    assert "stream" not in RunRequest.model_fields
